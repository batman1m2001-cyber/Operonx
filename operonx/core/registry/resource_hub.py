"""ResourceHub - centralized registry with lazy loading and pluggable storage."""

import functools
import hashlib
import importlib
import json
import warnings
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Dict, List, Optional, Tuple

from operonx.core.loggings import LOGGER
from operonx.core.utils.yaml_model import YamlModel

from .config_registry import REGISTRY
from .errors import (
    EnvVarUnsetError,
    ResourceCategoryError,
    ResourceConfigError,
    ResourceHubWarning,
    ResourceUnreachable,
)
from .shortcuts.health import HealthCheckResult


def _problems(error: Exception) -> List[str]:
    """One ``"field: why (got value)"`` line per thing wrong in a config that did not
    parse; pydantic's own text names the field but buries it in its error codes."""
    errors = getattr(error, "errors", None)
    if not callable(errors):
        return [str(error)]
    lines = []
    for found in errors():
        msg = str(found.get("msg", "")).removeprefix("Value error, ")
        loc = ".".join(str(part) for part in found.get("loc", ()))
        if not loc:
            lines.append(msg)  # a check over the whole config names its own field
            continue
        given = found.get("input")
        got = (
            "" if isinstance(given, dict) or found.get("type") == "missing" else f" (got {given!r})"
        )
        lines.append(f"{loc}: {msg}{got}")
    return lines or [str(error)]


from .storage import ConfigStorage, YamlConfigStorage

# Type hints for IDE support
if TYPE_CHECKING:
    from operonx.providers.auth.keycloak import KeycloakTokenProvider
    from operonx.providers.auth.oauth2 import OAuth2TokenProvider
    from operonx.providers.embeddings.base import BaseEmbedding
    from operonx.providers.llms.base import BaseLLM
    from operonx.providers.rerankers.base import BaseReranker


@dataclass
class CacheEntry:
    """Cache entry with config and instance (lazy loaded)."""

    config: YamlModel
    instance: Any = None
    #: The entry's ``rate_limit:`` (see :mod:`.rate_limit`), if it has one.
    rate_limit: Any = None


#: Resource categories whose instances expose ``get_token()``. An
#: ``api_key: "<category>:<name>"`` on any other resource is resolved by
#: fetching a bearer token from the named provider. Adding a category here
#: plus a ``REGISTRY.register`` is all a new auth scheme needs.
TOKEN_REF_PREFIXES = ("auth",)


#: The modules that register operonx's own categories when imported:
#: llm, embedding, reranking, vector_store, doc_store, decide, keycloak,
#: oauth2 (providers); langfuse, trace_local, trace_langfuse,
#: trace_clickhouse, run_store (telemetry).
_BUILTIN_CATEGORY_MODULES = (
    "operonx.providers.registry",
    "operonx.telemetry",
    "operonx.telemetry.consumers",
    "operonx.telemetry.runs",
)

#: Entry-point group a package uses to declare the categories it
#: registers. The entry point's name is the category and its value a
#: function taking no arguments that registers it::
#:
#:     [project.entry-points."operonx.resources"]
#:     kb_catalog = "operonx_kb.registry:register"
RESOURCE_ENTRY_POINT_GROUP = "operonx.resources"


@functools.cache
def _load_builtin_categories() -> None:
    """Import the modules that register operonx's own categories (once).

    A script that bootstraps and calls ``hub.get("run_store:…")`` before
    anything imported :mod:`operonx.telemetry.runs` must still resolve it.
    A module whose optional dependency is not installed registers
    nothing, and :meth:`ResourceHub.get` then says the category is
    unknown; a module of operonx's own that fails to import raises.
    """
    for module in _BUILTIN_CATEGORY_MODULES:
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as e:
            if (e.name or "").split(".")[0] == "operonx":
                raise
            LOGGER.debug(
                "%s not loaded (missing %s); its categories stay unregistered", module, e.name
            )


def _installed_entry_points() -> List[metadata.EntryPoint]:
    """Every installed entry point in :data:`RESOURCE_ENTRY_POINT_GROUP`."""
    return list(metadata.entry_points(group=RESOURCE_ENTRY_POINT_GROUP))


@functools.cache
def _plugin_entry_points() -> Dict[str, Tuple[metadata.EntryPoint, ...]]:
    """Installed ``operonx.resources`` entry points by category (read once)."""
    found: Dict[str, Tuple[metadata.EntryPoint, ...]] = {}
    for ep in _installed_entry_points():
        found[ep.name] = found.get(ep.name, ()) + (ep,)
    return found


def _load_plugin_category(category: str) -> bool:
    """Run the entry point that registers *category*, if a package has one.

    Only that one entry point is loaded, so a broken plugin for some other
    category cannot break this lookup. Returns False when no installed
    package declares the category.

    Raises:
        ResourceCategoryError: Two packages claim the category, or its
            entry point fails to load, is not a function, or runs without
            registering the category.
    """
    eps = _plugin_entry_points().get(category, ())
    if not eps:
        return False
    if len(eps) > 1:
        claims = ", ".join(f"{ep.value} ({_dist_name(ep)})" for ep in eps)
        raise ResourceCategoryError(
            f"Category {category!r} has {len(eps)} entry points in "
            f"{RESOURCE_ENTRY_POINT_GROUP!r}: {claims}. A category belongs to one "
            "package; uninstall one, or rename the category in one of them."
        )
    (ep,) = eps
    try:
        register = ep.load()
    except Exception as e:
        raise ResourceCategoryError(
            f"Category {category!r}: the entry point {ep.value!r} from "
            f"{_dist_name(ep)} failed to load ({type(e).__name__}: {e})."
        ) from e
    if not callable(register):
        raise ResourceCategoryError(
            f"Category {category!r}: the entry point {ep.value!r} from {_dist_name(ep)} "
            f"is a {type(register).__name__}, not a function. It must name a function "
            "taking no arguments that calls REGISTRY.register(ConfigClass, factory)."
        )
    register()
    if REGISTRY.get_class(category) is None:
        raise ResourceCategoryError(
            f"Category {category!r}: the entry point {ep.value!r} from {_dist_name(ep)} "
            f"ran but did not register category {category!r}. Its config class needs "
            f'`_category: ClassVar[str] = "{category}"`.'
        )
    LOGGER.debug("Loaded category %s from entry point %s", category, ep.value)
    return True


def _dist_name(ep: metadata.EntryPoint) -> str:
    dist = getattr(ep, "dist", None)
    return f"package {dist.name}" if dist is not None else "an installed package"


def _split_token_ref(api_key: Any) -> Optional[Tuple[str, str]]:
    """``"auth:databricks"`` -> ``("auth", "databricks")``, else None.

    Returns None for a static key, a non-string, or a prefix that is not a
    registered token provider — so ``"sk-proj:abc"`` stays a literal key
    rather than being mistaken for a reference.
    """
    if not isinstance(api_key, str):
        return None
    category, sep, name = api_key.partition(":")
    if not sep or not name or category not in TOKEN_REF_PREFIXES:
        return None
    return category, name


class ResourceHub:
    """Centralized registry for managing application resources.

    Features:
    - Lazy loading: resources are initialized on first access
    - Pluggable storage: YAML, JSON, or custom backend
    - Extensible: external packages register their configs and factories
      (``REGISTRY.register``, found through an ``operonx.resources``
      entry point when nothing imported the package)

    Example:
        hub = ResourceHub.from_yaml("configs/resources.yaml")
        llm = hub.get("llm:gpt-4o")
        index = hub.get("vector:docs")

        # Or use global hub
        from operonx.core.registry import ResourceHub
        llm = ResourceHub.instance().get("llm:gpt-4o")
    """

    _instance: ClassVar[Optional["ResourceHub"]] = None
    #: Goes up whenever a resource is registered or removed, or another hub is installed. An op that
    #: holds what it took from the hub (``LLMOp``) takes it again when this has moved, so a swap
    #: (``operonx.testing.fake_model``) reaches ops that already ran.
    revision: ClassVar[int] = 0

    def __init__(self, storage: ConfigStorage, source_path: Optional[Path] = None):
        """Initialize hub with storage backend.

        Args:
            storage: Storage backend for configs
            source_path: Absolute path of the file the storage was loaded
                from (set by ``from_yaml`` / ``from_json``). ``None`` for
                in-memory or test-injected storage. Used in error messages
                to tell the user where to fix things.
        """
        self._storage = storage
        self._cache: Dict[str, CacheEntry] = {}
        self._source_path: Optional[Path] = source_path
        #: In-memory ``alias -> real key`` map. See :meth:`alias`.
        self._aliases: Dict[str, str] = {}
        #: ``key -> target`` of each resource loaded with ``beside: target`` (see
        #: :meth:`_beside_folder`); registering or removing the target drops them.
        self._beside: Dict[str, str] = {}

    @property
    def source_path(self) -> Optional[Path]:
        """Absolute path the hub was loaded from, or ``None``."""
        return self._source_path

    # ========================================================================
    # Factory Methods
    # ========================================================================

    @classmethod
    def from_yaml(cls, path: str | Path) -> "ResourceHub":
        """Create hub with YAML file storage.

        Args:
            path: Path to YAML config file

        Returns:
            ResourceHub instance
        """
        abs_path = Path(path).resolve()
        storage = YamlConfigStorage(abs_path)
        return cls(storage, source_path=abs_path)

    @classmethod
    def from_json(cls, path: str | Path) -> "ResourceHub":
        """Create hub with JSON file storage.

        Args:
            path: Path to JSON config file

        Returns:
            ResourceHub instance
        """
        from .storage import JsonConfigStorage

        abs_path = Path(path).resolve()
        storage = JsonConfigStorage(abs_path)
        return cls(storage, source_path=abs_path)

    @classmethod
    def auto(cls) -> Optional["ResourceHub"]:
        """Try to install ResourceHub from ``./resources.yaml`` in CWD.

        Behavior:
        - If a hub is already installed, return it unchanged (idempotent).
        - If ``./resources.yaml`` exists, load it, install the singleton,
          and return the new hub.
        - If not found, emit a :class:`ResourceHubWarning` naming the path
          checked and return ``None``. No singleton is installed.

        Never raises. The warning is the early signal that setup is
        incomplete; silent miss would defer the problem to first
        resource resolution.
        """
        if cls._instance is not None:
            return cls._instance

        candidate = (Path.cwd() / "resources.yaml").resolve()
        if not candidate.exists():
            warnings.warn(
                f"No resources.yaml found at {candidate}. "
                "ResourceHub not installed; provider ops will fail at "
                "resolution. Call ResourceHub.from_yaml(<path>) with an "
                "explicit path if your file lives elsewhere.",
                ResourceHubWarning,
                stacklevel=2,
            )
            return None

        hub = cls.from_yaml(candidate)
        cls.set_instance(hub)
        return hub

    @classmethod
    def instance(cls) -> "ResourceHub":
        """Get the global ResourceHub singleton.

        Raises:
            RuntimeError: If no hub has been loaded. The message points at
                ``operonx.bootstrap()`` and ``ResourceHub.from_yaml(...)``
                as the two ways to install one.
        """
        if cls._instance is None:
            raise RuntimeError(
                "ResourceHub not initialized. Install one before resolving resources:\n"
                "  import operonx\n"
                "  operonx.bootstrap()                            # auto-discover ./resources.yaml + .env\n"
                "Or with an explicit path:\n"
                "  from operonx.core.registry import ResourceHub\n"
                "  ResourceHub.set_instance(ResourceHub.from_yaml('path/to/resources.yaml'))"
            )
        return cls._instance

    @classmethod
    def set_instance(cls, hub: "ResourceHub") -> None:
        """Install *hub* as the global singleton (used by ``ExecOp(...)``)."""
        cls._instance = hub
        ResourceHub.revision += 1

    @classmethod
    def reset_instance(cls) -> None:
        """Clear the global singleton. For tests only."""
        cls._instance = None
        ResourceHub.revision += 1

    @classmethod
    def guard(cls, prefix: str, fn: Any) -> Any:
        """Run ``fn(key, method, args, kwargs)`` before every call of every resource whose key starts with
        *prefix* — whichever op makes it; raising refuses the call (``operonx.core.registry.guards``). For the
        whole process, and for instances already handed out. Returns a function that removes the guard."""
        from .guards import add_guard, guard_instance

        remove = add_guard(prefix, fn)
        hub = cls._instance
        if hub is not None:
            for key, entry in hub._cache.items():
                if entry.instance is not None and key.startswith(prefix):
                    guard_instance(entry.instance, key=key)
        return remove

    # ========================================================================
    # Load Config (Lazy)
    # ========================================================================

    def _load_config(self, key: str) -> Optional[YamlModel]:
        """Load and parse a config from storage (lazy, cached once parsed).

        Returns None only when *key* is not declared. A declared key is
        either parsed into its category's config class or raises: nothing
        unparsed is cached, so a category that registers later still
        resolves.

        Raises:
            ResourceCategoryError: No package registers the key's category
                (or the ``type:`` it names).
            KeyError: The config does not parse as its class.
        """
        key = self._resolve_alias(key)
        if key in self._cache:
            return self._cache[key].config

        config_data = self._storage.load_one(key)
        if config_data is None:
            return None

        # Extract category from key prefix: "llm:gpt-4" -> "llm"
        category = key.split(":")[0] if ":" in key else None
        if not category:
            LOGGER.warning("Invalid key format, missing category: %s", key)
            return None

        config_class = self._config_class(key, category, config_data)
        # Parse config (exclude type and _class fields)
        data = {k: v for k, v in config_data.items() if k not in ("type", "_class")}
        # not the provider's: the hub enforces it on whatever it builds
        rate_limit = None
        if "rate_limit" in data:
            from .rate_limit import RateLimit

            try:
                rate_limit = RateLimit.parse(data.pop("rate_limit"), key=key)
            except ValueError as e:
                raise KeyError(f"Resource '{key}' in {self._source_label()}: {e}") from e
        beside = data.pop("beside", None)  # nor the provider's: the hub reads it
        folder = self._beside_folder(key, config_class, beside) if beside is not None else None
        try:
            # If config class has create_config, use it to dispatch to subclass
            if hasattr(config_class, "create_config"):
                config = config_class.create_config(data)
            else:
                config = config_class.model_validate(data)
        except Exception as e:
            raise ResourceConfigError(
                key, self._source_label(), config_class.__name__, _problems(e)
            ) from e
        config = self._from_its_folder(config, folder)

        self._cache[key] = CacheEntry(config=config, rate_limit=rate_limit)
        if beside is not None:
            self._beside[key] = self._resolve_alias(str(beside))
        return config

    def _beside_folder(self, key: str, config_class: type, beside: Any) -> Path:
        """The folder of the file the resource *beside* names (its first file field that is
        set), for *key*'s relative file fields. Only its config is read, nothing is opened."""
        where = f"Resource '{key}' in {self._source_label()}: beside"
        if not isinstance(beside, str) or not beside:
            raise KeyError(f"{where} names a resource key (`beside: store:main`), not {beside!r}")
        target = self._resolve_alias(beside)
        if target == key:
            raise KeyError(f"{where} names itself: name the resource whose file this one sits by")
        if not getattr(config_class, "_file_fields", ()):
            raise KeyError(
                f"{where} {beside!r}: {config_class.__name__} has no file field to place"
            )
        if not self.declares(target):
            raise KeyError(f"{where} {beside!r}, which is not declared")
        raw = self._storage.load_one(target) or {}
        if "beside" in raw:
            raise KeyError(
                f"{where} {beside!r}, which is itself beside {raw['beside']!r}: name the "
                "resource that has the file (one hop)"
            )
        config = self._load_config(target)
        for name in getattr(type(config), "_file_fields", ()):
            value = getattr(config, name, None)
            if isinstance(value, str) and value:
                return Path(value).parent
        raise KeyError(f"{where} {beside!r}, which has no file field set (a file to sit by)")

    def _config_class(self, key: str, category: str, config_data: Dict[str, Any]) -> type:
        """The config class for *key*: by category, else by its ``type:``.

        A category nobody registered yet is looked for first among
        operonx's own (:func:`_load_builtin_categories`), then among
        installed ``operonx.resources`` entry points.
        """
        config_class = REGISTRY.get_class(category)
        if config_class is None:
            _load_builtin_categories()
            config_class = REGISTRY.get_class(category)
        if config_class is None and _load_plugin_category(category):
            config_class = REGISTRY.get_class(category)
        if config_class is not None:
            return config_class

        named = config_data.get("type") or config_data.get("_class")
        if named:
            config_class = REGISTRY.get_class(str(named))
            if config_class is None:
                raise ResourceCategoryError(
                    f"Resource '{key}' names type {named!r}, which no package registers "
                    "as a config class or category."
                )
            return config_class

        raise ResourceCategoryError(
            f"Resource '{key}' in {self._source_label()}: no package registers category "
            f"{category!r}. operonx's own categories are "
            f"{', '.join(sorted(REGISTRY.categories())) or '(none loaded)'}; a missing one "
            "of those means its extra is not installed (pip install operonx[providers]). "
            "A category of your own needs REGISTRY.register(ConfigClass, factory) before "
            "first use, or, in a package, an entry point in "
            f'[project.entry-points."{RESOURCE_ENTRY_POINT_GROUP}"] named {category!r}.'
        )

    def _from_its_folder(self, config: YamlModel, beside: Optional[Path] = None) -> YamlModel:
        """A config's file fields (its class's ``_file_fields``, a store's ``path``) read from
        the resources file's folder when they are relative, not from the working directory;
        from *beside* (the folder of another resource's file, ``beside:``) when that is given."""
        fields = getattr(type(config), "_file_fields", ())
        if not fields or (self._source_path is None and beside is None):
            return config
        folder = beside if beside is not None else self._source_path.parent  # type: ignore[union-attr]
        update = {}
        for name in fields:
            value = getattr(config, name, None)
            if isinstance(value, str) and value and not Path(value).is_absolute():
                update[name] = str(folder / value)
        return config.model_copy(update=update) if update else config

    def _source_label(self) -> str:
        return str(self._source_path) if self._source_path else "<in-memory storage>"

    def _hash_of(self, config: YamlModel) -> str:
        """Create MD5 hash of config for unique identification."""
        return hashlib.md5(config.model_dump_json().encode()).hexdigest()[:8]

    def _key_of(self, config: YamlModel) -> str:
        """Create registry key from config category and model/name/hash."""
        config_type = type(config)

        # Use _category if available, otherwise derive from class name
        if hasattr(config_type, "_category"):
            category = getattr(config_type, "_category")
        else:
            category = config_type.__name__.replace("Config", "").lower()

        # Resource based on model uses model name
        if hasattr(config, "model") and config.model:
            return f"{category}:{config.model}"

        # Resource based on name
        if hasattr(config, "name") and config.name:
            return f"{category}:{config.name}"

        # Fallback to hash
        return f"{category}:{self._hash_of(config)}"

    # ========================================================================
    # Public API
    # ========================================================================

    # ========================================================================
    # Aliases
    # ========================================================================

    def alias(self, alias_key: str, target_key: str) -> None:
        """Point ``alias_key`` at an existing resource, in memory only.

        For naming a *role* at the call site while an operator still
        chooses the resource that fills it::

            hub.alias("llm:scanner", f"llm:{os.environ['LLM_RESOURCE_KEY']}")
            # graph stays literal: LLMOp.of(resource="scanner", ...)

        That keeps the wiring readable to tooling — which can only see a
        literal — without freezing the model choice into the graph.

        **Not** :meth:`register`: that persists through to storage and
        rewrites ``resources.yaml``, losing its comments. This touches
        nothing on disk and lasts for the life of the hub.

        Resolution is one hop, applied on every lookup, so re-aliasing
        later repoints existing call sites. A cached *instance* under the
        old target is unaffected — it is keyed by the real name.

        Args:
            alias_key: The name call sites use, e.g. ``"llm:scanner"``.
            target_key: An existing resource key, e.g. ``"llm:db-gemini-3-flash"``.

        Raises:
            ValueError: The alias would point at itself, or *target_key*
                is itself an alias — one hop only, so a chain that could
                silently become a cycle is refused at declaration time
                rather than hanging at first use.
        """
        if alias_key == target_key:
            raise ValueError(f"alias {alias_key!r} cannot point at itself")
        if target_key in self._aliases:
            raise ValueError(
                f"alias target {target_key!r} is itself an alias "
                f"(-> {self._aliases[target_key]!r}); point {alias_key!r} at the "
                "real key instead — aliases resolve one hop only"
            )
        self._aliases[alias_key] = target_key
        LOGGER.debug("Aliased: %s -> %s", alias_key, target_key)

    def aliases(self) -> Dict[str, str]:
        """A copy of the ``alias -> real key`` map."""
        return dict(self._aliases)

    def unalias(self, alias_key: str) -> bool:
        """Drop an alias. Returns True if one was removed."""
        return self._aliases.pop(alias_key, None) is not None

    def _resolve_alias(self, key: str) -> str:
        """One hop, or the key unchanged."""
        return self._aliases.get(key, key)

    def keys(self) -> List[str]:
        """Every declared key: those in storage, then any registered in
        memory only. Parses nothing — :meth:`get` reports a key that does
        not build, and :meth:`health_check` reports all of them."""
        declared = list(self._storage.load_all())
        return declared + [k for k in self._cache if k not in declared]

    def declares(self, key: str) -> bool:
        """Whether *key* is configured, without loading it.

        Unlike :meth:`has` this parses nothing and caches nothing: a check
        made before a project has imported the module that registers a
        custom category must not leave that key cached as a raw dict that
        :meth:`get` then refuses."""
        key = self._resolve_alias(key)
        return key in self._cache or self._storage.load_one(key) is not None

    def has(self, key: str) -> bool:
        """Whether *key* is configured. The same question as
        :meth:`declares`: it parses nothing, so it neither fails on a
        category not registered yet nor caches anything."""
        return self.declares(key)

    def get(self, key: str) -> Any:
        """Get resource instance by key (lazy load on first access).

        Args:
            key: Registry key of resource

        Returns:
            Initialized resource instance

        Raises:
            KeyError: If key not found, its config does not parse, or the
                resource failed to initialize. The message says which,
                with ``source_path`` (and the available keys when the key
                is missing) so the user can tell which fix to apply.
            ResourceCategoryError: A ``KeyError`` for a key whose category
                no package registers.
            EnvVarUnsetError: If the resource references a ``${VAR}``
                whose env var is unset. Subclass of ``RuntimeError`` for
                backwards compatibility.
        """
        key = self._resolve_alias(key)
        if key not in self._cache or self._cache[key].instance is None:
            key = self._resolve_alias(key)

        # Return cached instance if available
        if key in self._cache and self._cache[key].instance is not None:
            instance = self._cache[key].instance
            # Refresh the bearer token if this resource carries a provider
            self._refresh_token(instance)
            return instance

        # Load config from storage. ``EnvVarUnsetError`` from missing
        # ``${VAR}`` interpolation propagates as-is (branch 4) — distinct
        # from the "key not found" path below.
        config = self._load_config(key)
        if config is None:
            raise KeyError(self._not_found_message(key))

        # Resolve a token reference if configured
        # (api_key: "auth:xxx")
        resolved_config = self._resolve_token_ref(config)
        create_config = resolved_config or config

        # Lazy initialize resource
        try:
            instance = REGISTRY.create(create_config)
        except Exception as e:
            LOGGER.warning("Failed to create resource '%s': %s", key, e)
            raise KeyError(f"Resource '{key}' failed to initialize: {e}") from e

        if instance is None:
            raise KeyError(f"Cannot create resource for '{key}': factory returned None")

        # Attach the provider so a later cache hit can refresh the token.
        ref = _split_token_ref(getattr(config, "api_key", None))
        if resolved_config is not None and ref is not None:
            provider = self.get(f"{ref[0]}:{ref[1]}")
            instance._token_provider = provider
            instance._original_config = config

        limit = self._cache[key].rate_limit
        if limit is not None:
            from .rate_limit import limit_instance

            limit_instance(instance, limit, key=key)
        from .guards import guard_instance, guards_for

        if guards_for(key):  # outside the limit: a refused call takes no slot
            guard_instance(instance, key=key)
        self._cache[key].instance = instance
        LOGGER.debug("Lazy loaded resource: %s", key)

        return self._cache[key].instance

    def get_config(self, key: str) -> YamlModel:
        """Get config object of resource.

        Args:
            key: Registry key

        Returns:
            Resource config

        Raises:
            KeyError: If key not found
        """
        config = self._load_config(key)
        if config is None:
            raise KeyError(self._not_found_message(key))
        return config

    def _not_found_message(self, key: str) -> str:
        """Build a 'not found' error string with available keys + source.

        Disambiguates branch (3) from branch (1)/(2): the user knows the
        hub is configured (``source_path`` is shown) and that the key
        simply isn't present (``Available`` is shown).
        """
        try:
            available = sorted(self._storage.load_all().keys())
        except Exception:
            available = sorted(self._cache.keys())
        source = self._source_label()
        if available:
            avail_str = ", ".join(repr(k) for k in available)
            return f"Resource '{key}' not found in {source}.\n  Available: [{avail_str}]"
        return (
            f"Resource '{key}' not found in {source}.\n  (No resources loaded — file may be empty.)"
        )

    def register(
        self, config: YamlModel, registry_key: Optional[str] = None, *, persist: bool = True
    ) -> str:
        """Register new resource config.

        Args:
            config: Resource config object
            registry_key: Custom key (auto-generated if not provided)
            persist: Write it to the hub's storage (for a hub loaded from
                ``resources.yaml``, that file). ``False`` keeps it in this
                process only: a resource the application derives at run time
                (a per-tenant path, a test's temporary folder) without
                rewriting the project's configuration.

        Returns:
            Registry key used
        """
        if not registry_key:
            registry_key = self._key_of(config)

        # Create instance immediately
        instance = REGISTRY.create(config)
        self._cache[registry_key] = CacheEntry(config=config, instance=instance)
        self._beside.pop(registry_key, None)  # by hand: not beside anything
        self._drop_beside(registry_key)
        ResourceHub.revision += 1

        # Persist to storage (no type field needed - category is in the key)
        if persist:
            config_dict = json.loads(config.model_dump_json(exclude_none=True))
            self._storage.save(registry_key, config_dict)

        LOGGER.debug("Registered: %s", registry_key)
        return registry_key

    def remove(self, key: str) -> bool:
        """Remove resource from registry.

        Args:
            key: Registry key to remove

        Returns:
            True if removed, False if not found
        """
        if not self.declares(key):
            return False
        key = self._resolve_alias(key)

        if key in self._cache:
            del self._cache[key]
            ResourceHub.revision += 1
        self._beside.pop(key, None)
        self._drop_beside(key)

        self._storage.remove(key)
        LOGGER.debug("Removed: %s", key)
        return True

    def _drop_beside(self, target: str) -> None:
        """Forget what was loaded beside *target*: each is read again on its next ``get``."""
        for key in [k for k, t in self._beside.items() if t == target]:
            self._cache.pop(key, None)
            del self._beside[key]

    def clear(self):
        """Clear all resources from registry and storage."""
        keys = list(self._cache.keys())
        self._cache.clear()
        ResourceHub.revision += 1
        for key in keys:
            self._storage.remove(key)
        LOGGER.debug("Cleared all resources")

    def close(self):
        """Close storage connection and cleanup."""
        if self._storage:
            self._storage.close()

    # ========================================================================
    # Internal helpers (keycloak token resolution)
    # ========================================================================

    def _refresh_token(self, instance) -> None:
        """Refresh the bearer token on a cached instance — :func:`refresh_token`."""
        refresh_token(instance)

    def _resolve_token_ref(self, config: YamlModel) -> Optional[YamlModel]:
        """Swap an ``api_key: "<provider>:<name>"`` for a live token.

        Returns a copy of *config* carrying the token, or None when the
        api_key is a literal — which is also what a non-``api_key``
        resource gets, so callers can pass any config in.
        """
        ref = _split_token_ref(getattr(config, "api_key", None))
        if ref is None:
            return None
        category, name = ref

        try:
            resolved_token = self._resolve_api_key(config.api_key)
        except Exception as e:
            raise KeyError(f"{category} '{name}' failed ({type(e).__name__}: {e})") from e

        config_dict = config.model_dump()
        config_dict["api_key"] = resolved_token
        return type(config).model_validate(config_dict)

    # ========================================================================
    # API Key Resolution (for keycloak references)
    # ========================================================================

    def _resolve_api_key(self, api_key: str) -> str:
        """Resolve an api_key value, following token-provider references.

        A value of the form ``"<provider>:<name>"`` where *provider* is one
        of :data:`TOKEN_REF_PREFIXES` is replaced by a live bearer token
        from that resource. Anything else is returned untouched.

        Args:
            api_key: Either a static key or a ``'<provider>:<name>'``
                reference.

        Returns:
            Resolved API key string.

        Example:
            # Static key - returned as-is
            _resolve_api_key("sk-xxx") -> "sk-xxx"

            # Keycloak reference - fetches token
            _resolve_api_key("auth:myapp") -> "eyJ..." (actual token)

            # OAuth2 client_credentials reference - fetches token
            _resolve_api_key("auth:databricks") -> "eyJ..." (actual token)
        """
        ref = _split_token_ref(api_key)
        if ref is None:
            return api_key
        category, name = ref
        provider = self.get(f"{category}:{name}")
        return provider.get_token()

    # ========================================================================
    # Warmup
    # ========================================================================

    async def warmup(self, key: str, **kwargs: Any) -> None:
        """Pre-warm a resource's connection (e.g. LLM prompt cache).

        Forces lazy-load of the resource, then calls its ``warmup()``
        method if it exists. For LLM providers this typically sends a
        minimal API request to establish the TCP+TLS connection and
        optionally seed the server-side prompt cache.

        Args:
            key: Registry key (e.g. ``"llm:default"``)
            **kwargs: Passed to the resource's ``warmup()`` method
                      (e.g. ``system_prompt="..."`` for LLMs)

        Example::

            hub = ResourceHub.instance()
            await hub.warmup("llm:default", system_prompt=sys_prompt)
        """
        try:
            resource = self.get(key)
            if hasattr(resource, "warmup"):
                result = resource.warmup(**kwargs)
                # Support both sync and async warmup methods
                if hasattr(result, "__await__"):
                    await result
                LOGGER.debug("Warmup completed: %s", key)
            else:
                LOGGER.debug("Resource '%s' has no warmup method, skipping", key)
        except Exception as exc:
            LOGGER.warning("Warmup failed for '%s' (non-fatal): %s", key, exc)

    # ========================================================================
    # Health Check
    # ========================================================================

    def health_check(
        self,
        keys: Optional[List[str]] = None,
        *,
        probe: bool = False,
        timeout: float = 2.0,
    ) -> HealthCheckResult:
        """Check all or specified resources: does each build, and answer?

        Args:
            keys: Keys to check. None checks every configured resource.
            probe: Also open a TCP connection to whatever address the
                config points at. Building a client opens no socket, so
                without this a hub full of corporate endpoints reports
                healthy on a laptop with the VPN down — and the real
                symptom arrives later as every call timing out one at a
                time. Resources with no address (in-memory, filesystem)
                are built and not probed.

                Off by default: this method has always meant "does it
                construct", and flipping that would quietly change the
                answer for every existing caller. ``require_reachable``
                turns it on.
            timeout: Seconds to wait for the connection. Short on purpose:
                the point is to fail at startup rather than across a batch,
                so a slow answer is as useful to us as no answer.

        Returns:
            HealthCheckResult. Never raises for an unhealthy resource — see
            ``require_reachable`` for the version that stops the flow.

        Example:
            result = hub.health_check()
            if not result.healthy:
                print(f"Unhealthy resources: {result.failed}")
        """
        check_keys = keys if keys else self.keys()
        results: Dict[str, bool] = {}
        errors: Dict[str, str] = {}

        for key in check_keys:
            try:
                instance = self.get(key)
            except Exception as e:
                results[key] = False
                errors[key] = str(e)
                LOGGER.warning("Health check failed for '%s': %s", key, e)
                continue

            if not probe:
                results[key] = True
                continue

            reason = self._probe_endpoint(key, instance, timeout)
            results[key] = reason is None
            if reason is not None:
                errors[key] = reason
                LOGGER.warning("Resource '%s' unreachable: %s", key, reason)

        return HealthCheckResult(
            results=results,
            errors=errors,
        )

    def _probe_endpoint(self, key: str, instance: Any, timeout: float) -> Optional[str]:
        """Why *key*'s address did not answer, or None. Local → None."""
        from .shortcuts.reachability import endpoint_of
        from .shortcuts.reachability import probe as _probe

        config = getattr(instance, "config", None) or self.get_config(key)
        if config is None:
            return None
        address = endpoint_of(config)
        if address is None:
            return None
        return _probe(address[0], address[1], timeout=timeout)

    def require_reachable(
        self,
        *keys: str,
        timeout: float = 2.0,
    ) -> HealthCheckResult:
        """Check the named resources and **raise** if any cannot be reached.

        No arguments checks every configured resource::

            hub.require_reachable()                       # all of them
            hub.require_reachable("llm:scorer", "embed:corpus")

        Every failure is collected before raising, so one run names
        everything that is missing rather than the first thing.

        Raises:
            ResourceUnreachable: when any checked resource failed.
        """
        result = self.health_check(list(keys) or None, probe=True, timeout=timeout)
        if not result.healthy:
            raise ResourceUnreachable({k: result.errors.get(k, "unhealthy") for k in result.failed})
        return result


# ============================================================================
# Bearer tokens on a live instance
# ============================================================================


def _token_provider(instance) -> Any:
    return getattr(instance, "_token_provider", None)


def refresh_token(instance) -> None:
    """Put the token provider's current token on *instance*, if it has one.

    A resource whose ``api_key`` is ``"auth:<name>"``
    gets the token minted when it was built. The provider renews in the
    background, but the renewed token reaches the instance only through this
    — so anything that keeps an instance across requests (``LLMOp`` does, for
    the life of the op) calls it before each one. Cheap on the hot path: the
    provider returns its cached token until expiry, a lock and a clock read.
    """
    provider = _token_provider(instance)
    if provider is None:
        return
    fresh_token = provider.get_token()
    if hasattr(instance, "client"):
        instance.client.api_key = fresh_token
    if hasattr(instance, "config"):
        instance.config.api_key = fresh_token


def invalidate_token(instance) -> bool:
    """Drop the cached token behind *instance* and put a newly fetched one on it.

    For a 401 on a token the provider still considers valid (revoked, or the
    two clocks disagree). False when *instance* has a literal key: nothing to renew.
    """
    provider = _token_provider(instance)
    if provider is None:
        return False
    provider.invalidate()
    refresh_token(instance)
    return True
