"""Unified registry for operonx packages.

Provides a centralized resource management system. Access the singleton
via ``ResourceHub.instance()``; it is installed automatically when you
construct an ``ExecOp`` engine.

Basic usage:
    from operonx.core.registry import ResourceHub

    hub = ResourceHub.instance()
    llm = hub.get("llm:gpt-4o")

Extension from other packages:
    from operonx.core.registry import REGISTRY
    from my_package.configs import MyConfig

    def register():
        REGISTRY.register(MyConfig, lambda c: MyBackend(c))

    # and in the package's pyproject.toml, so the hub finds it without
    # anyone importing my_package first:
    #   [project.entry-points."operonx.resources"]
    #   custom = "my_package.registry:register"

Config class requirements:
    class MyConfig(YamlModel):
        _category: ClassVar[str] = "custom"    # Category (matches key prefix)
        _static: ClassVar[bool] = True         # optional: built once from files, never
                                               # changed while the process runs (an
                                               # agent's definition): a transform may
                                               # read it (lint B2)
        ...
"""

from .config_registry import (
    REGISTRY,
    ConfigEntry,
    ConfigRegistry,
)
from .errors import (
    BOOTSTRAP_ENV_PATHS,
    EnvVarUnsetError,
    ResourceCategoryError,
    ResourceConfigError,
    ResourceHubWarning,
    ResourceUnreachable,
)
from .resource_hub import (
    CacheEntry,
    ResourceHub,
)
from .shortcuts import (
    HealthCheckResult,
)
from .storage import (
    ConfigStorage,
    JsonConfigStorage,
    YamlConfigStorage,
)

__all__ = [
    # Registry
    "ConfigRegistry",
    "ConfigEntry",
    "REGISTRY",
    # Hub
    "ResourceHub",
    "CacheEntry",
    "HealthCheckResult",
    "ResourceUnreachable",
    "ResourceCategoryError",
    "ResourceConfigError",
    # Errors and warnings
    "ResourceHubWarning",
    "EnvVarUnsetError",
    "BOOTSTRAP_ENV_PATHS",
    # Storage backends
    "ConfigStorage",
    "YamlConfigStorage",
    "JsonConfigStorage",
]
