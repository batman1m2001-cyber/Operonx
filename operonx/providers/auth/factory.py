"""Factory function for creating authentication providers.

The Keycloak backend is imported lazily inside `create_auth()` so that
`from operonx.providers.auth.factory import create_auth` works on a
tier-1 install (no `httpx`). The missing-dep ImportError surfaces only
when a caller actually instantiates the auth provider.
"""

from .config import AuthConfig, HmacConfig, KeycloakTokenConfig, OAuth2TokenConfig


def create_auth(config: AuthConfig) -> "KeycloakTokenProvider":  # noqa: F821
    """Create the backend of an ``auth:`` resource: an :class:`HmacSigner` for
    ``api_type: hmac``, an :class:`OAuth2TokenProvider` for ``api_type: oauth2``, else a
    KeycloakTokenProvider.

    Args:
        config: KeycloakTokenConfig instance (or an OAuth2TokenConfig).

    Returns:
        KeycloakTokenProvider instance (OAuth2TokenProvider for an OAuth2TokenConfig).

    Raises:
        ImportError: with a pointer to the right `operonx[<extra>]`
            install if `httpx` (or another keycloak dep) is missing.
    """
    if isinstance(config, HmacConfig):
        from .hmac import HmacSigner

        return HmacSigner(config)
    try:
        from .keycloak import KeycloakTokenProvider
    except ImportError as e:
        raise ImportError(
            "KeycloakTokenProvider requires additional packages.\n"
            "  Install with: pip install operonx[providers]\n"
            f"  Original error: {e}"
        ) from e
    if isinstance(config, OAuth2TokenConfig):
        return create_oauth2(config)
    return KeycloakTokenProvider(config)


def create_oauth2(config: "OAuth2TokenConfig") -> "OAuth2TokenProvider":  # noqa: F821
    """Create an OAuth2TokenProvider from config.

    Args:
        config: OAuth2TokenConfig instance.

    Returns:
        OAuth2TokenProvider instance.

    Raises:
        ImportError: with a pointer to the right `operonx[<extra>]`
            install if `httpx` is missing.
    """
    try:
        from .oauth2 import OAuth2TokenProvider
    except ImportError as e:
        raise ImportError(
            "OAuth2TokenProvider requires additional packages.\n"
            "  Install with: pip install operonx[providers]\n"
            f"  Original error: {e}"
        ) from e
    return OAuth2TokenProvider(config)
