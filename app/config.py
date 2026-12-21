from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Deploy mode — "development" relaxes some checks; "production" enforces them
    env: str = "development"

    # API Configuration — comma-separated list of allowed origins (no trailing slashes).
    # In production at least one origin must be set; empty/wildcard rejected at startup.
    frontend_cors_origins: str = "http://localhost:3000"

    # Per-user rate limit on /api/converse (slowapi syntax).
    converse_rate_limit: str = "30/minute"

    # Hard cap for inbound audio (bytes). Requests with Content-Length above this are rejected before reading.
    max_audio_bytes: int = 10 * 1024 * 1024

    # Per-turn LLM hard timeout (seconds). Outer wait_for cap.
    llm_turn_timeout_seconds: int = 45

    # Per-LLM-call timeout passed into ChatGoogleGenerativeAI.
    llm_call_timeout_seconds: int = 30

    # Owner timezone — used by the node clock and the scheduler. Must be a valid IANA name.
    owner_timezone: str = "Asia/Kolkata"

    # Owner identity (single-owner assistant)
    owner_first_name: str = ""
    owner_phone: str = ""
    owner_clerk_user_id: str = ""
    # Only trust "caller ID == owner's phone" as the owner when forwarded calls are known
    # to carry the ORIGINAL caller's number. Off by default (see design doc).
    owner_caller_id_trusted: bool = False

    # Fernet key for encrypting the owner's Google refresh token at rest.
    token_encryption_key: str = ""

    # Google OAuth (owner's own calendar)
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = ""
    frontend_base_url: str = "http://localhost:3000"

    # Telegram (owner notifications + approvals)
    telegram_bot_token: str = ""
    telegram_owner_chat_id: str = ""
    telegram_webhook_secret: str = ""

    # Shared secret the phone provider must present to open a media stream (see call_service/stream_auth.py).
    call_stream_secret: str = ""
    # Shared secret the scheduler sends to POST /api/tasks/tick (reminders and the daily briefing).
    cron_secret: str = ""

    # Pending bookings from unknown callers expire after this many hours.
    pending_expiry_hours: int = 24

    # Google AI
    google_api_key: str = ""

    # LLM
    llm_model: str = "gemini-2.5-flash"

    # STT (Groq Whisper API)
    groq_api_key: str = ""
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_api_base: str = "https://api.groq.com/openai/v1"
    # Whisper language hint (ISO 639-1, e.g. "en" or "hi"). Empty = auto-detect.
    stt_language: str = ""

    # TTS
    # Free Microsoft Edge voices (edge-tts). The Hindi voice reads any reply with Devanagari in it.
    edge_tts_voice: str = "en-IN-NeerjaNeural"
    edge_tts_voice_hi: str = "hi-IN-SwaraNeural"

    # Database
    db_url: str = "sqlite:///./receptionist.db"

    # Clerk Auth — publishable key encodes the JWKS host; secret key is for backend Clerk SDK use.
    next_public_clerk_publishable_key: str = ""
    clerk_secret_key: str = ""

    # Optional: expected audience claim for Clerk JWT. If empty, audience is not enforced
    # (Clerk default templates don't issue `aud`). Keep empty unless you've configured a JWT template.
    clerk_jwt_audience: str = ""

    # Google Calendar to read/write as the owner ("primary" = owner's main calendar)
    google_calendar_id: str = "primary"


settings = Settings()


def _validate_for_production() -> None:
    """Fail loudly at startup if production env is missing required config."""
    if settings.env.lower() != "production":
        return
    missing = []
    if not settings.google_api_key:
        missing.append("GOOGLE_API_KEY")
    if not settings.groq_api_key:
        missing.append("GROQ_API_KEY")
    if not settings.next_public_clerk_publishable_key:
        missing.append("NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY")
    origins = [o.strip() for o in settings.frontend_cors_origins.split(",") if o.strip()]
    if not origins:
        missing.append("FRONTEND_CORS_ORIGINS (must list at least one origin)")
    if "*" in origins:
        raise RuntimeError("FRONTEND_CORS_ORIGINS=* is not allowed in production (allow_credentials=True).")
    for name in (
        "owner_clerk_user_id",
        "token_encryption_key",
        "telegram_bot_token",
        "telegram_owner_chat_id",
        "telegram_webhook_secret",
        "google_oauth_client_id",
        "google_oauth_client_secret",
        "google_oauth_redirect_uri",
    ):
        if not getattr(settings, name):
            missing.append(name.upper())
    if settings.db_url.startswith("sqlite"):
        missing.append("DB_URL (sqlite is not allowed in production)")
    if missing:
        raise RuntimeError(f"Production config missing: {', '.join(missing)}")


def get_allowed_origins() -> list[str]:
    """Parse FRONTEND_CORS_ORIGINS, dropping empty entries. Never returns [''] or ['*']."""
    origins = [o.strip() for o in settings.frontend_cors_origins.split(",") if o.strip()]
    return [o for o in origins if o != "*"]
