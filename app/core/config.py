from ipaddress import IPv4Network, IPv6Network, ip_network
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Read from environment variables first, then from a .env file if present.
    # extra="ignore" skips variables we don't use here (e.g. POSTGRES_PASSWORD).
    # hide_input_in_errors keeps values (which include secrets) out of the
    # error message when a setting is missing or invalid.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str
    jwt_secret_key: str
    jwt_expire_minutes: int = 30

    store_name: str = "ShopAssist"

    ai_provider: str = "openrouter"
    ai_model: str
    ai_base_url: str = "https://openrouter.ai/api/v1"
    # Optional here so the app (and tests) can start without it;
    # the AI service fails cleanly if it's missing when a reply is needed.
    openrouter_api_key: str | None = None
    # Long enough for a model that thinks before it answers (Ultra can take
    # over 20 seconds) and for OpenRouter to try the fallback if it can't
    ai_timeout_seconds: float = 45
    # Room for models that reason before answering, so replies aren't cut off
    ai_max_tokens: int = 1000
    # Models to try, in order, if AI_MODEL can't answer (comma separated).
    # Sent as OpenRouter's fallback list, so one model's outage doesn't stop chat.
    ai_fallback_models: str = ""

    embedding_model: str = "nvidia/nemotron-3.5-embed-1b:free"
    # Must match the size of the chunks.embedding column, which is fixed
    # by the migration. Changing it also needs a new migration.
    embedding_dimensions: int = 2048

    # Knowledge base retrieval: at most this many chunks per question...
    rag_top_k: int = 4
    # ...and only those at least this similar (cosine similarity, -1 to 1).
    # Tuned with the retrieval quality check (python -m app.cli.quality retrieval):
    # relevant documents scored 0.269 or more, uncovered questions 0.225 or less.
    # Scores depend on EMBEDDING_MODEL: check this again when it changes.
    rag_min_similarity: float = 0.25
    # Documents always added to the store information, by file name without
    # ".md", comma separated. "contact" means customers always get support details.
    rag_always_include: str = "contact"

    # Knowledge uploads (admin only). Each limit gets a 413 when exceeded.
    upload_max_file_bytes: int = 5 * 1024 * 1024  # 5 MB
    upload_max_pdf_pages: int = 200
    # A DOCX is a zip file: its unpacked size is checked before parsing
    upload_max_docx_uncompressed_bytes: int = 20 * 1024 * 1024  # 20 MB
    upload_max_chars: int = 60_000
    # 64 = one embedding batch, so every upload costs exactly one request
    upload_max_chunks: int = 64

    # Browser origins allowed to call the API (comma separated), e.g. the
    # Vercel frontend. Never "*".
    allowed_origins: str = "http://localhost:5173"

    # The store's time zone (an IANA name such as Africa/Lagos): where the
    # admin dashboard's days start and end
    store_timezone: str = "UTC"

    # Guest chat: visitors chat without an account, within limits that protect
    # the AI quota. With it off, POST /auth/guest and guests' messages get 403.
    guest_chat_enabled: bool = True
    # Customer messages one guest may send in total...
    guest_message_limit: int = Field(10, ge=1)
    # ...all guests together may send per day (in STORE_TIMEZONE)...
    guest_daily_limit: int = Field(15, ge=1)
    # ...and one guest may send per minute
    guest_messages_per_minute: int = Field(5, ge=1)
    # How long a guest's token lasts; the token is the only key to their chat
    guest_token_hours: int = Field(24, ge=1)
    # Guests and their conversations are deleted after this many days
    guest_retention_days: int = Field(7, ge=1)
    # Guests one client IP may create per hour (counted in memory)
    guest_create_per_hour: int = Field(5, ge=1)
    # Claims of a guest's chats (POST /auth/claim-guest) one client IP may
    # make per minute (counted in memory)
    claim_guest_per_minute: int = Field(10, ge=1)
    # Login attempts one client IP may make per minute, counting every one
    login_per_minute_per_ip: int = Field(10, ge=1)
    # Failed logins one email may have in LOGIN_FAILURE_WINDOW_MINUTES before
    # logins for it wait (any email typed, registered or not). The account
    # itself is never locked: the wait ends on its own. Counted in memory.
    login_failures_per_email: int = Field(5, ge=1)
    login_failure_window_minutes: int = Field(15, ge=1)
    # Accounts one client IP may try to create per hour (counted in memory)
    register_per_hour_per_ip: int = Field(5, ge=1)
    # Connections from these networks are Render's proxy, so their
    # CF-Connecting-IP header (set by Cloudflare) is the visitor's address.
    # Anyone else's is ignored. See app/services/client_ip.py.
    trusted_proxy_networks: str = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7"

    @field_validator("trusted_proxy_networks")
    @classmethod
    def valid_networks(cls, value: str) -> str:
        for network in value.split(","):
            if network.strip():
                try:
                    ip_network(network.strip())
                except ValueError:
                    raise ValueError(f"TRUSTED_PROXY_NETWORKS must be IP networks such as 10.0.0.0/8, not {network.strip()!r}")
        return value

    @property
    def trusted_proxy_network_list(self) -> list[IPv4Network | IPv6Network]:
        return [ip_network(n.strip()) for n in self.trusted_proxy_networks.split(",") if n.strip()]

    @field_validator("store_timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"STORE_TIMEZONE must be an IANA time zone name such as Africa/Lagos, not {value!r}")
        return value

    @property
    def store_zone(self) -> ZoneInfo:
        return ZoneInfo(self.store_timezone)

    @field_validator("allowed_origins")
    @classmethod
    def no_wildcard_origin(cls, value: str) -> str:
        if "*" in value:
            raise ValueError('ALLOWED_ORIGINS must list exact origins; "*" is not allowed')
        return value

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def ai_models(self) -> list[str]:
        """AI_MODEL first, then each fallback, without repeats."""
        models = [self.ai_model] + [m.strip() for m in self.ai_fallback_models.split(",") if m.strip()]
        return list(dict.fromkeys(models))

    @property
    def rag_always_include_list(self) -> list[str]:
        return [name.strip() for name in self.rag_always_include.split(",") if name.strip()]

    @field_validator("database_url")
    @classmethod
    def use_psycopg_driver(cls, url: str) -> str:
        if not url.strip():
            # e.g. an empty shell variable passed with "-e DATABASE_URL"
            raise ValueError("DATABASE_URL is empty")
        # Hosts such as Neon give URLs starting with postgresql:// (or postgres://).
        # SQLAlchemy reads that as "use psycopg2", which isn't installed, so switch
        # it to psycopg (version 3). Options such as ?sslmode=require are kept and
        # passed on to the database driver unchanged.
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url


settings = Settings()
