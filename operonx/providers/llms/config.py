from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Optional, Sequence, Union

from pydantic import Field, field_validator, model_validator

from operonx.core.utils import YamlModel

#: How a resource produces an answer that must match a schema.
StructuredOutput = Literal["native", "tool", "prompted"]
#: How a resource carries an agent's tool calls.
ToolCalling = Literal["api", "schema", "none"]


class LLMType(Enum):
    OPENAI = "openai"
    AZURE = "azure"
    VLLM = "vllm"
    GEMINI = "gemini"
    ANTHROPIC = "anthropic"
    #: Claude behind Databricks ``/serving-endpoints`` — keeps Anthropic
    #: content-parts and ``cache_control`` intact for prompt caching.
    DB_ANTHROPIC = "db-anthropic"
    #: Gemini behind Databricks ``/ai-gateway/mlflow/v1`` — a strict
    #: OpenAI-compat surface that rejects Anthropic-only fields.
    DB_GEMINI = "db-gemini"
    #: A scripted LLM, no network (``operonx.providers.llms.fake``).
    FAKE = "fake"
    #: A headless Claude Code session, signed in as the VS Code extension is — no API key
    #: (``operonx.providers.llms.claude_code``).
    CLAUDE_CODE = "claude-code"


class CompletionConfig(YamlModel):
    """LLM completion request parameters

    Parameters:
        temperature: Controls randomness in response generation (0.0 = deterministic)
        top_p: Nucleus sampling parameter controlling response diversity
        n: Number of completions to generate
        stream: Whether to stream responses back as they are generated
        stop: Sequence(s) at which to stop generating
        max_tokens: Maximum number of tokens to generate
        frequency_penalty: Penalty for using frequent tokens
        presence_penalty: Penalty for token repetition
        response_format: Format specification for the response
    """

    temperature: float = 0.0
    top_p: float = 0.1
    n: Optional[int] = None
    stream: bool = True
    stop: Optional[Union[str, Sequence[str]]] = None
    max_tokens: Optional[int] = None
    frequency_penalty: Optional[float] = None
    presence_penalty: Optional[float] = None
    response_format: Optional[dict] = None


class LLMConfig(YamlModel):
    """Base configuration for LLM Interactions

    Parameters:
        api_type: Type of LLM API to use
        completion: Configuration parameters for completion requests
        proxy (str | None, optional): Proxy URL for requests. Defaults to None.
        cost_per_input_token: Cost in USD per input token (for manual cost tracking)
        cost_per_output_token: Cost in USD per output token (for manual cost tracking)
        cost_per_cached_token: Cost in USD per prompt token read from the cache
            (``usage.cached_tokens``); unset, the input rate
        cost_per_cache_write_token: Cost in USD per prompt token written to the
            cache (``usage.cache_write_tokens``); unset, the input rate
        retry: The transport retry of each request, in ``Retry``'s words
            (``{max_attempts: 3, initial: 1, max_interval: 30}``); unset, none.
        max_retries: The old form of ``retry:``: extra attempts (0 = none).
        retry_base_delay: The old form of ``retry:``'s ``initial``, in seconds.
        retry_min_delay: The old form of ``retry:``'s ``min_interval``.
        retry_max_delay: The old form of ``retry:``'s ``max_interval``.
        retry_on_empty: Retry a 200 whose message content is empty.
        generation_extras: Merged into every request (``reasoning_effort: low``); a null
            value removes the key.
        timeout: Seconds any one network wait of a request may take; unset, a 120 s read.
        structured_output: How a schema-bound answer is asked for: ``native``
            (``response_format``), ``tool`` or ``prompted``.
        tool_calling: How tools are offered: ``api``, ``schema`` (in the prompt) or ``none``.
    """

    _category: ClassVar[str] = "llm"

    api_type: LLMType
    proxy: str | None = None
    # Cost per token in USD (for gateways/models without automatic pricing).
    # The last two are named after the usage keys they price; how they enter
    # a call's cost is `operonx.providers.ops.llm.price`.
    cost_per_input_token: float | None = None
    cost_per_output_token: float | None = None
    cost_per_cached_token: float | None = None
    cost_per_cache_write_token: float | None = None

    # ---- Transport retry ---------------------------------------------------
    #
    # Applies to RateLimitError, APIConnectionError, APITimeoutError, 5xx,
    # and — when `retry_on_empty` — an HTTP 200 whose message content is
    # null/empty. That last case covers a known Anthropic quirk: on
    # transient overload the API answers 200 with null content and
    # stop_reason=null, which is a failure wearing a success's clothes.
    #
    # This is NOT `LLMOp.max_retries`, which is the *semantic* re-ask when
    # a parser or validator rejects a well-formed response. A gateway that
    # rate-limits needs backoff here, not a re-prompt.
    max_retries: int = 0  # 0 = disabled; e.g. 10 to retry up to 10 times
    retry_base_delay: float = 5.0  # seconds; doubles per attempt before jitter
    retry_min_delay: float = 0.0  # floor on jitter (never sleep less than this)
    retry_max_delay: float = 60.0  # cap on jitter range (one full QPM window)
    retry_on_empty: bool = True  # retry a 200 that carries empty content
    # The same, in the one vocabulary every retry takes (operonx.Retry):
    # `retry: {max_attempts: 3, initial: 1, max_interval: 30}`. Replaces the
    # four keys above, which stay as its aliases; set one or the other.
    retry: Optional[Dict[str, Any]] = None

    # ---- Per-resource generation knobs -------------------------------------
    #
    # Merged into every `generate()` call for this resource. Vendor params
    # with no first-class field live here — `reasoning_effort: low` for
    # Gemini, `thinking: {type: enabled, budget_tokens: N}` for Anthropic.
    #
    # A **null value removes the key** from the request rather than sending
    # null, which is how a resource opts out of a default: Claude 4.6
    # rejects a request carrying both `temperature` and `top_p`, so it
    # declares `top_p: null`.
    generation_extras: Optional[Dict] = None

    # ---- Request timeout ---------------------------------------------------
    #
    # Seconds any one network wait of a request may take: connecting,
    # sending, and each read. A non-streamed answer arrives in one read, so
    # this bounds the whole request; a stream gets it per chunk, not over
    # the whole answer — a deadline over a stream belongs to the caller.
    # It fails as the SDK's timeout error, which the transport retry above
    # and a fallback chain treat like any other. None keeps the shared
    # client's limits (a 120 s read), which is what a gateway that accepts
    # and never answers costs.
    timeout: Optional[float] = None

    # ---- Structured output -------------------------------------------------
    #
    # How this resource gives an answer that must match a schema, declared
    # because gateways disagree and fail silently (docs/AGENTS_V2_PLAN.md
    # §2c): one enforces `response_format: json_schema`, another constrains
    # a valid schema and ignores an invalid one, another 404s.
    #   native    send `response_format: {type: json_schema, ...}`
    #   tool      force a call to one tool whose parameters are the schema
    #   prompted  describe the shape in the prompt and parse the text
    # Whichever is used, the caller still validates the answer: a forced
    # tool's arguments were measured unchecked on a live gateway. The
    # default is the one every gateway can do. `operonx-agents probe
    # <resource>` measures an endpoint and prints what to declare.
    structured_output: StructuredOutput = "prompted"

    # ---- Tool calling ------------------------------------------------------
    #
    # How an agent's tool calls travel to and from this endpoint
    # (docs/SCHEMA_TOOLS_PLAN.md). A property of the endpoint, never of
    # the agent or the tool: the same tools run on either wire.
    #   api     the API's own `tools=` / `tool_choice=` (the default)
    #   schema  no `tools=` is ever sent: the tools are listed in the
    #           system prompt and each reply is constrained by a
    #           json_schema to one tool call or the final answer. For an
    #           endpoint that enforces json_schema but has no tool calling
    #           (vLLM without --tool-call-parser); needs
    #           `structured_output: native`.
    #   none    the endpoint carries no tools; an agent with tools is
    #           refused before its first request.
    # `operonx-agents probe <resource>` measures it and prints what to
    # declare.
    tool_calling: ToolCalling = "api"

    @field_validator(
        "cost_per_input_token",
        "cost_per_output_token",
        "cost_per_cached_token",
        "cost_per_cache_write_token",
    )
    @classmethod
    def _price_not_negative(cls, value: Optional[float], info: Any) -> Optional[float]:
        if value is not None and value < 0:
            raise ValueError(f"{info.field_name} is a price and cannot be negative, got {value}")
        return value

    @model_validator(mode="after")
    def _retry_builds(self) -> "LLMConfig":
        from operonx.core.policy import check_resource_retry

        check_resource_retry(self, attempts=1, initial=5.0, max_interval=60.0)
        return self

    @model_validator(mode="after")
    def _structured_output_supported(self) -> "LLMConfig":
        if self.api_type == LLMType.ANTHROPIC and self.structured_output == "native":
            raise ValueError(
                "structured_output: native is not available on an anthropic resource: its "
                "backend sends no response_format. Declare structured_output: tool (a forced "
                "tool call) or prompted."
            )
        if self.tool_calling == "schema" and self.structured_output != "native":
            raise ValueError(
                "tool_calling: schema carries tool calls inside a json_schema, so it needs "
                f"structured_output: native (this resource declares {self.structured_output!r}). "
                "Declare native only where the endpoint enforces json_schema: `operonx-agents "
                "probe <resource>` measures both."
            )
        if self.tool_calling == "none" and self.structured_output == "tool":
            raise ValueError(
                "structured_output: tool forces a call through the API's tools=, which "
                "tool_calling: none says this endpoint lacks. Declare structured_output: native "
                "or prompted."
            )
        return self

    @classmethod
    def create_config(cls, config_data: Dict) -> "LLMConfig":
        """Create appropriate LLM config based on the api_type

        Parameters:
            config_data: Dictionary containing configuration data including api_type

        Returns:
            An instance of the appropriate LLMConfig subclass

        Raises:
            ValueError: If api_type is not recognized or missing
        """
        if "api_type" not in config_data:
            raise ValueError("api_type is required in config_data")

        api_type_value = config_data.get("api_type")
        # Handle both string and enum values
        if isinstance(api_type_value, str):
            try:
                api_type = LLMType(api_type_value)
            except ValueError:
                raise ValueError(f"Unsupported api_type: {api_type_value}")
        elif isinstance(api_type_value, LLMType):
            api_type = api_type_value
        else:
            raise ValueError(
                f"api_type must be a string or LLMType enum, got {type(api_type_value)}"
            )

        # Create the appropriate config based on api_type
        if api_type == LLMType.OPENAI:
            return OpenAIConfig(**config_data)
        elif api_type == LLMType.AZURE:
            return AzureConfig(**config_data)
        elif api_type == LLMType.GEMINI:
            return GeminiConfig(**config_data)
        elif api_type == LLMType.VLLM:
            # Assuming VLLM uses same structure as OpenAI
            return OpenAIConfig(**config_data)
        elif api_type == LLMType.ANTHROPIC:
            return AnthropicConfig(**config_data)
        elif api_type in (LLMType.DB_ANTHROPIC, LLMType.DB_GEMINI):
            # Both Databricks families speak the OpenAI wire format and
            # need the same fields (api_key, base_url, model). Only the
            # message normalisation differs, and that lives in the backend
            # class rather than in config.
            return OpenAIConfig(**config_data)
        elif api_type == LLMType.FAKE:
            return FakeConfig(**config_data)
        elif api_type == LLMType.CLAUDE_CODE:
            return ClaudeCodeConfig(**config_data)
        else:
            raise ValueError(f"Unsupported api_type: {api_type}")

    @classmethod
    def from_yaml_file(cls, file_path: Path) -> "LLMConfig":
        """Read yaml file and return appropriate LLMConfig instance based on api_type

        Overrides the parent method to return the correct LLMConfig subclass

        Parameters:
            file_path: Path to the YAML configuration file

        Returns:
            An instance of the appropriate LLMConfig subclass
        """
        config_data = cls.read_yaml(file_path)
        return cls.create_config(config_data)


class OpenAIConfig(LLMConfig):
    """Configuration for OpenAI-compatible endpoints

    Parameters:
        api_key: Authentication key for the OpenAI API
        base_url: Base URL for API requests
        model: Name of the model to use
        batch_size: Maximum requests per batch job (default: 50000, OpenAI limit)
        batch_flush_interval: Seconds before auto-flushing pending batch requests (default: 60.0)
        batch_poll_interval: Seconds between batch status checks (default: 30.0)
        batch_timeout: Maximum wait time for batch completion in seconds (default: 86400 = 24h)
    """

    api_type: LLMType = LLMType.OPENAI  # Auto-assigned
    api_key: str
    base_url: str
    model: str
    # Batch API configuration
    batch_size: int = 50000
    batch_flush_interval: float = 60.0
    batch_poll_interval: float = 30.0
    batch_timeout: float = 86400.0


class AzureConfig(LLMConfig):
    """Configuration for Azure-compatible endpoints

    Parameters:
        api_key: Authentication key for the Azure API
        api_version: Version of the Azure API to use
        azure_endpoint: Base URL for Azure API requests
        model: Name of the deployment to use
    """

    api_type: LLMType = LLMType.AZURE  # Auto-assigned
    api_key: str
    api_version: str
    azure_endpoint: str
    model: str


class GeminiConfig(LLMConfig):
    """Configuration for Gemini-compatible endpoints

    Parameters:
        project_id: Google Cloud project identifier
        private_key_id: ID of the service account private key
        private_key: Service account private key in PEM format
        client_email: Service account email address
        client_id: Service account client ID
        auth_uri: OAuth2 authorization endpoint
        token_uri: OAuth2 token endpoint
        auth_provider_x509_cert_url: X.509 certificate URL for the auth provider
        client_x509_cert_url: X.509 certificate URL for the client
        universe_domain: Google API domain
        location: Google Cloud region for Gemini API
        model_name: Gemini model version to use
    """

    api_type: LLMType = LLMType.GEMINI  # Auto-assigned
    project_id: str
    private_key_id: str
    private_key: str
    client_email: str
    client_id: str
    auth_uri: str = "https://accounts.google.com/o/oauth2/auth"
    token_uri: str = "https://oauth2.googleapis.com/token"
    auth_provider_x509_cert_url: str = "https://www.googleapis.com/oauth2/v1/certs"
    client_x509_cert_url: str
    universe_domain: str = "googleapis.com"

    # Gemini model configuration
    location: str = "us-central1"
    model: str = "gemini-2.0-flash-001"


class AnthropicConfig(LLMConfig):
    """Configuration for Anthropic Claude endpoints

    Parameters:
        api_key: Anthropic API key
        base_url: Base URL for API requests
        model: Model name (e.g. claude-3-haiku-20240307)
        anthropic_version: API version header
    """

    api_type: LLMType = LLMType.ANTHROPIC
    api_key: str
    base_url: str = "https://api.anthropic.com"
    model: str = "claude-3-haiku-20240307"
    anthropic_version: str = "2023-06-01"


class FakeConfig(LLMConfig):
    """``api_type: fake``: answers from ``script`` (see
    :mod:`operonx.providers.llms.fake`) — text, tool calls, an HTTP status,
    a delay. ``chunk_size``: characters per streamed chunk."""

    model: str = "fake"
    script: List[Any] = Field(default_factory=lambda: ["ok"])
    chunk_size: int = 4


class ClaudeCodeConfig(LLMConfig):
    """``api_type: claude-code``: a Claude Code session as the model (see
    :mod:`operonx.providers.llms.claude_code`).

    Parameters:
        model: ``haiku``, ``sonnet``, ``opus``, or a full Claude model id.
        home: Where the sign-ins of this resource live (default ``~/.operonx/claude``): one directory
            per account, ``_shared`` for the sign-in with no account.
        machine_login: Fall back to the machine's own Claude Code login when nothing else is signed in.
            True suits a developer's machine; a server for other people sets False.
        accounts: ``any`` — a caller with no sign-in of their own uses the shared one, then the
            machine's; ``own`` — every caller must be signed in themselves.
        parallel: Processes at once per sign-in; further calls wait.
        timeout: Seconds one answer may take (default 900).
    """

    api_type: LLMType = LLMType.CLAUDE_CODE
    model: str = "sonnet"
    home: Optional[str] = None
    machine_login: bool = True
    accounts: str = "any"
    parallel: int = 2

    @model_validator(mode="after")
    def _known_accounts(self) -> "ClaudeCodeConfig":
        if self.accounts not in ("any", "own"):
            raise ValueError(f"claude-code accounts: {self.accounts!r} — 'any' or 'own'")
        return self
