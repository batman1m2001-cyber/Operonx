"""Unified config registry for all resource types."""

import threading
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple, Type

from operonx.core.kinds import KINDS
from operonx.core.loggings import LOGGER
from operonx.core.utils.yaml_model import YamlModel

#: The 1.57 resource categories that took the name of their kind in operonx 2
#: (``docs/V2_BLOCK_CONTRACTS.md`` §1.5): ``embedding`` is ``embed``. The old names are read
#: through 2.x, in ``resources.yaml``, in ``Block.of(resource="embedding:bge")`` and in code,
#: with one deprecation warning per name, and removed in 3. ``keycloak`` and ``oauth2`` are both
#: ``auth``: an ``auth:`` resource names one of them as its ``api_type``, and each keeps its own
#: config class under its old name, so an old entry is read without one.
RENAMED_CATEGORIES: Dict[str, str] = {
    old: k.resource_category for k in KINDS for old in k.category_1x if old != k.resource_category
}
_OLD_NAMES: Dict[str, Tuple[str, ...]] = {}
for _old, _new in RENAMED_CATEGORIES.items():
    _OLD_NAMES[_new] = _OLD_NAMES.get(_new, ()) + (_old,)
_WARNED: set = set()
_WARNED_LOCK = threading.Lock()


def current_category(category: str) -> str:
    """The name *category* has in operonx 2: itself, or for a 1.57 name the kind's
    (``embedding`` → ``embed``). An old name is warned of once per process, as a
    ``DeprecationWarning`` and in the log (Python hides the first outside ``__main__``)."""
    new = RENAMED_CATEGORIES.get(category)
    if new is None:
        return category
    with _WARNED_LOCK:
        first = category not in _WARNED
        _WARNED.add(category)
    if first:
        message = (
            f"the resource category {category!r} is {new!r} in operonx 2: write "
            f"'{new}:<name>' in resources.yaml and in resource=. The old name is read through "
            "2.x and removed in 3"
        )
        warnings.warn(message, DeprecationWarning, stacklevel=3)
        LOGGER.warning(f"[resources] {message}")
    return new


def other_names(key: str) -> Tuple[str, ...]:
    """*key* under each other name of its category (``embedding:bge`` ↔ ``embed:bge``;
    ``auth:x`` → ``keycloak:x``, ``oauth2:x``); empty when its category was not renamed."""
    category, sep, name = key.partition(":")
    if not sep:
        return ()
    new = RENAMED_CATEGORIES.get(category)
    others = (new,) if new else _OLD_NAMES.get(category, ())
    return tuple(f"{other}:{name}" for other in others)


def other_name(key: str) -> Optional[str]:
    """The first of :func:`other_names`, or None when its category was not renamed."""
    found = other_names(key)
    return found[0] if found else None


@dataclass
class ConfigEntry:
    """Entry containing config class and its factory."""

    config_class: Type[YamlModel]
    factory: Callable[[YamlModel], Any]


class ConfigRegistry:
    """Unified registry for all config types.

    Each category has exactly one config class registered.
    Resolution: category -> ConfigEntry (config_class + factory).

    Usage:
        # Register a config class with its factory
        REGISTRY.register(LLMConfig, LLMFactory.create)

        # Get config class by category
        config_class = REGISTRY.get_class("llm")

        # Create instance from config
        instance = REGISTRY.create(config)
    """

    _instance: Optional["ConfigRegistry"] = None

    def __init__(self):
        # category -> ConfigEntry (one per category)
        self._entries: Dict[str, ConfigEntry] = {}
        # class name -> ConfigEntry (for lookup by class name / backward compat)
        self._class_entries: Dict[str, ConfigEntry] = {}

    @classmethod
    def instance(cls) -> "ConfigRegistry":
        """Get global singleton instance."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls):
        """Reset singleton (for testing)."""
        cls._instance = None

    def register(self, config_class: Type[YamlModel], factory: Callable[[YamlModel], Any]) -> None:
        """Register config class with factory.

        Args:
            config_class: Config class with _category attribute
            factory: Callable to create resource instance from config
        """
        category = getattr(config_class, "_category", "_default")
        entry = ConfigEntry(config_class=config_class, factory=factory)

        # Check duplicate category
        existing = self._entries.get(category)
        if existing and existing.config_class != config_class:
            raise ValueError(
                f"Duplicate category '{category}': "
                f"{existing.config_class.__name__} vs {config_class.__name__}"
            )

        # Register by category
        self._entries[category] = entry

        # The by-class-name index, read by `get_entry` and by resource
        # type resolution below — not a compatibility shim.
        self._class_entries[config_class.__name__] = entry

        LOGGER.debug("Registered: %s -> %s", category, config_class.__name__)

    def get_entry(
        self,
        category: str,
    ) -> Optional[ConfigEntry]:
        """Lookup ConfigEntry by category; a 1.57 name (``embedding``) finds its kind's
        (``embed``), with a deprecation warning."""
        entry = self._entries.get(category)
        if entry:
            return entry
        if category in RENAMED_CATEGORIES:
            entry = self._entries.get(RENAMED_CATEGORIES[category])
            if entry:
                current_category(category)
                return entry

        # Fallback to class name
        return self._class_entries.get(category)

    def get_class(
        self,
        category: str,
    ) -> Optional[Type[YamlModel]]:
        """Get config class by category."""
        entry = self.get_entry(category)
        return entry.config_class if entry else None

    def get_factory(self, config_class: Type[YamlModel]) -> Optional[Callable]:
        """Get factory for a config class."""
        entry = self._class_entries.get(config_class.__name__)
        return entry.factory if entry else None

    def create(self, config: YamlModel) -> Any:
        """Create resource instance from config.

        Args:
            config: Config object to create instance from

        Returns:
            Resource instance

        Raises:
            ValueError: If no factory registered for config type
        """
        config_type = type(config)

        # Try exact match first
        entry = self._class_entries.get(config_type.__name__)

        # If not found, try parent classes (for inheritance)
        if not entry:
            for parent_type in config_type.__mro__[1:]:
                entry = self._class_entries.get(parent_type.__name__)
                if entry:
                    break

        if not entry:
            raise ValueError(f"No factory registered for {config_type.__name__}")

        return entry.factory(config)

    def clear(self):
        """Clear all registrations."""
        self._entries.clear()
        self._class_entries.clear()

    def categories(self) -> list[str]:
        """List all registered categories."""
        return list(self._entries.keys())


# Global singleton
REGISTRY = ConfigRegistry.instance()
