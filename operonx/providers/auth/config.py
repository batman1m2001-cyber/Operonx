"""Configuration of an ``auth:<name>`` resource: the token to call out with.

One category, ``auth`` (operonx 2, ``docs/V2_BLOCK_CONTRACTS.md``, ``auth``), whose
``api_type`` names the backend: ``keycloak`` (:class:`KeycloakTokenConfig`) or ``oauth2``
(:class:`OAuth2TokenConfig`). The 1.57 categories ``keycloak:`` and ``oauth2:`` are read
through 2.x, each with one deprecation warning, and removed in 3.
"""

from enum import Enum
from typing import Any, ClassVar, Dict, Optional

from operonx.core.utils import YamlModel


class AuthType(Enum):
    """The backends an ``auth:`` resource can name."""

    KEYCLOAK = "keycloak"
    OAUTH2 = "oauth2"


class AuthConfig(YamlModel):
    """The token to call out with: ``auth:databricks``, named by ``api_key: auth:databricks``
    on a model's resource or by ``auth: auth:databricks`` on an ``http:`` resource.

    ::

        auth:databricks:
          api_type: oauth2
          token_url: https://workspace.cloud.databricks.com/oidc/v1/token
          client_id: ${DATABRICKS_CLIENT_ID}
          client_secret: ${DATABRICKS_CLIENT_SECRET}

    Attributes:
        api_type: Which backend: ``keycloak`` or ``oauth2``. The other fields are that
            backend's.
    """

    _category: ClassVar[str] = "auth"

    api_type: AuthType

    @classmethod
    def create_config(cls, config_data: Dict[str, Any]) -> "AuthConfig":
        """The backend's config, by ``api_type``. Read under a 1.57 category (``keycloak:``,
        ``oauth2:``), the class is that category's and ``api_type`` may be left out."""
        if cls is not AuthConfig:
            return cls.model_validate(config_data)
        api_type = config_data.get("api_type")
        if api_type is None:
            raise ValueError("an auth: resource names its backend: api_type: keycloak or oauth2")
        kind = api_type if isinstance(api_type, AuthType) else AuthType(api_type)
        backend = KeycloakTokenConfig if kind is AuthType.KEYCLOAK else OAuth2TokenConfig
        return backend.model_validate(config_data)


class KeycloakTokenConfig(AuthConfig):
    """Configuration for Keycloak token-based authentication.

    Used for fetching access tokens from a Keycloak/identity endpoint
    to authenticate with other services (e.g., LLM APIs).

    Attributes:
        url: The endpoint URL to fetch tokens from
        name: Client/application name for authentication
        secret: Client secret for authentication
        token_path: JSON path to extract the access token from response
        expires_in_path: Optional JSON path to extract token expiry (seconds)
        refresh_interval: Background refresh interval in seconds (default: 3600)
        refresh_buffer: Seconds before expiry to trigger refresh (default: 300)

    Example YAML:
        auth:myapp:
          api_type: keycloak
          url: https://identity.example.com/client/connect
          name: my_app
          secret: my_secret
          token_path: accessToken
          expires_in_path: expiresIn
          refresh_interval: 3600
    """

    _category: ClassVar[str] = "keycloak"

    api_type: AuthType = AuthType.KEYCLOAK
    url: str
    name: str
    secret: str
    token_path: str = "accessToken"
    expires_in_path: Optional[str] = "expiresIn"
    refresh_interval: float = 3600.0  # Background refresh every 1 hour
    refresh_buffer: float = 300.0  # Refresh 5 minutes before expiry


class OAuth2TokenConfig(AuthConfig):
    """Configuration for OAuth2 ``client_credentials`` authentication.

    The sibling of :class:`KeycloakTokenConfig` for endpoints that speak
    plain OAuth2 rather than Keycloak's response shape — Databricks,
    Azure AD, and anything else issuing tokens from a
    ``grant_type=client_credentials`` POST with HTTP basic auth.

    Attributes:
        token_url: The OAuth2 token endpoint URL.
        client_id: OAuth2 client ID (also the HTTP basic username).
        client_secret: OAuth2 client secret (also the basic password).
        scope: OAuth2 scope, space-separated if multiple.
        token_path: JSON key holding the access token in the response.
        expires_in_path: Optional JSON key holding the lifetime in seconds.
            When absent, the token is assumed good for 59 minutes.
        refresh_interval: Background refresh interval in seconds.
        refresh_buffer: Seconds before expiry at which to refresh.
        verify_ssl: TLS verification on the token request. Defaults to
            **False** because these endpoints commonly sit behind a
            corporate TLS-inspecting proxy whose CA is not in the image's
            trust store. Set it to ``true`` wherever the chain does
            validate — the request carries the client secret, so an
            unverified connection is worth closing when you can.

    Example YAML::

        auth:databricks:
          api_type: oauth2
          token_url: https://workspace.cloud.databricks.com/oidc/v1/token
          client_id: ${DATABRICKS_CLIENT_ID}
          client_secret: ${DATABRICKS_CLIENT_SECRET}
          scope: all-apis
          refresh_interval: 1800
    """

    _category: ClassVar[str] = "oauth2"

    api_type: AuthType = AuthType.OAUTH2
    token_url: str
    client_id: str
    client_secret: str
    scope: str = "all-apis"
    token_path: str = "access_token"
    expires_in_path: Optional[str] = "expires_in"
    refresh_interval: float = 3600.0
    refresh_buffer: float = 300.0
    verify_ssl: bool = False
