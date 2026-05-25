from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Google AI
    google_api_key: str = ""

    # LLM
    llm_model: str = "gemini-2.5-flash"

    # Whisper STT
    whisper_model: str = "base.en"

    # TTS
    edge_tts_voice: str = "en-US-AriaNeural"

    # FAISS / RAG
    faiss_index_path: str = "data/faiss_index"
    policies_dir: str = "data/policies"

    # Database
    db_url: str = "sqlite:///./receptionist.db"


settings = Settings()
