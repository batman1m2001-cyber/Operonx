"""Configuration of an ``auth:<name>`` resource: the token to call out with.

One category, ``auth`` (operonx 2, ``docs/V2_BLOCK_CONTRACTS.md``, ``auth``), whose
``api_type`` names the backend: ``keycloak`` (:class:`KeycloakTokenConfig`), ``oauth2``
(:class:`OAuth2TokenConfig`) or ``hmac`` (:class:`HmacConfig`). Each backend gives
``apply(request)``, which an ``http:`` resource's client calls on every request.
"""

from enum import Enum
from typing import Any, ClassVar, Dict, Optional

from operonx.core.utils import YamlModel


class AuthType(Enum):
    """The backends an ``auth:`` resource can name."""

    KEYCLOAK = "keycloak"
    OAUTH2 = "oauth2"
    HMAC = "hmac"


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
        api_type: Which backend: ``keycloak``, ``oauth2`` or ``hmac``. The other fields are
            that backend's.
    """

    _category: ClassVar[str] = "auth"

    api_type: AuthType

    @classmethod
    def create_config(cls, config_data: Dict[str, Any]) -> "AuthConfig":
        """The backend's config, by ``api_type``; called on a backend's class, that class."""
        if cls is not AuthConfig:
            return cls.model_validate(config_data)
        api_type = config_data.get("api_type")
        if api_type is None:
            raise ValueError(
                "an auth: resource names its backend: api_type: keycloak, oauth2 or hmac"
            )
        kind = api_type if isinstance(api_type, AuthType) else AuthType(api_type)
        backend = {
            AuthType.KEYCLOAK: KeycloakTokenConfig,
            AuthType.OAUTH2: OAuth2TokenConfig,
            AuthType.HMAC: HmacConfig,
        }[kind]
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


class HmacConfig(AuthConfig):
    """A request signed with a shared secret (HMAC-SHA256), as Binance's signed endpoints ask.

    Each request's query string, as sent, gets ``timestamp_param`` (ms since the epoch) and
    ``params`` added, then ``signature_param``: the hex HMAC-SHA256 of that query string with
    ``secret``. The key goes in the ``key_header`` header. An empty ``key`` or ``secret``
    fails the call ``denied`` before anything is sent.

    Attributes:
        key: The API key, sent as the ``key_header`` header.
        secret: The secret the query string is signed with. Never sent.
        key_header: The header the key is sent as (``X-MBX-APIKEY``); none when unset.
        timestamp_param: The query parameter given the time in ms, added before signing;
            none when unset.
        params: Query parameters added to every request before signing
            (``{recvWindow: 10000}``), after the timestamp.
        signature_param: The query parameter the signature is sent as, last.

    Example YAML::

        auth:binance:
          api_type: hmac
          key: ${BINANCE_API_KEY:}
          secret: ${BINANCE_API_SECRET:}
          key_header: X-MBX-APIKEY
          timestamp_param: timestamp
          params: {recvWindow: 10000}
          signature_param: signature
        http:binance: {base_url: https://api.binance.com, auth: auth:binance}
    """

    api_type: AuthType = AuthType.HMAC
    key: str = ""
    secret: str = ""
    key_header: Optional[str] = None
    timestamp_param: Optional[str] = None
    params: Dict[str, Any] = {}
    signature_param: str = "signature"
