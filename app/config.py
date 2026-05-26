from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # API Configuration
    frontend_cors_origins: str = "http://localhost:3000"

    # Google AI
    google_api_key: str = ""

    # LLM
    llm_model: str = "gemini-2.5-flash"

    # Whisper STT
    whisper_model: str = "base.en"

    # TTS
    edge_tts_voice: str = "en-US-AriaNeural"

    # RAG
    policies_dir: str = "data/policies"

    # Database
    db_url: str = "sqlite:///./receptionist.db"

    # Clerk Auth
    next_public_clerk_publishable_key: str = ""
    clerk_secret_key: str = ""

    # Google Calendar (Service Account)
    google_credentials_file: str = "credentials.json"   # Path to service account JSON key file
    google_calendar_id: str = "primary"                  # Set to your hospital calendar ID after creation

settings = Settings()
