# Voice AI Receptionist

A HIPAA-conscious Voice AI Hospital Receptionist. Patients speak into their browser, the backend transcribes locally with Whisper, routes the query through a LangGraph state machine powered by **Gemini 2.5 Flash**, retrieves hospital policies via a FAISS RAG pipeline, handles appointment booking via SQLite, and streams synthesised speech back sentence-by-sentence over SSE.

## Architecture

```
Browser (MediaRecorder) → POST /api/converse (multipart audio)
                        ← SSE stream (status | stt_result | text_chunk | audio_chunk | done)

FastAPI
  └── AudioService.transcribe()    # faster-whisper (local, CPU)
  └── LangGraph (Gemini 2.5 Flash)
        ├── chat_node              # LLM reasoning + tool-calling
        ├── tool_node
        │     ├── search_hospital_policy   # FAISS RAG
        │     ├── check_availability       # SQLite query
        │     └── book_appointment         # SQLite write
        └── SSE: sentence-by-sentence TTS (edge-tts, local)
```

## Setup

### 1. Clone & install dependencies

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env and add your GOOGLE_API_KEY
```

### 3. Run the server

```bash
uvicorn app.main:app --reload
```

On first startup, the server will:
- Create the SQLite database and seed it with sample doctors and slots
- Load the Whisper STT model (`base.en`)
- Build the FAISS vector index from `data/policies/` (or load from disk if it already exists)

Open your browser at **http://localhost:8000**

### 4. Rebuild the FAISS index (after updating policy docs)

```bash
python -m scripts.build_index
```

## Project Structure

```
app/
  main.py           # FastAPI app factory + lifespan
  config.py         # Pydantic settings (.env)
  api/routes.py     # POST /api/converse (SSE endpoint)
  services/
    audio_service.py    # STT (faster-whisper) + TTS (edge-tts)
    session_store.py    # In-memory session history
  graph/
    state.py        # AgentState TypedDict
    nodes.py        # chat_node, tool_node
    edges.py        # should_use_tools conditional edge
    builder.py      # Compiled LangGraph StateGraph
  tools/
    rag_tool.py     # @tool: search_hospital_policy
    db_tools.py     # @tool: check_availability, book_appointment
  db/
    database.py     # SQLAlchemy engine + session
    models.py       # Doctor, AppointmentSlot, Patient
    seed.py         # Sample data seeder

data/policies/      # Hospital policy .txt files (RAG source)
data/faiss_index/   # Persisted FAISS index (auto-generated)
frontend/           # Vanilla HTML/CSS/JS client
scripts/
  build_index.py    # Rebuild FAISS index from policy docs
```

## SSE Event Reference

| Event | Payload | Description |
|---|---|---|
| `status` | `{"message": "..."}` | Pipeline progress updates |
| `stt_result` | `{"transcript": "..."}` | Whisper transcription |
| `text_chunk` | `{"text": "..."}` | One sentence of the LLM response |
| `audio_chunk` | `{"audio": "<base64>", "fmt": "mp3"}` | TTS audio for one sentence |
| `done` | `{"session_id": "..."}` | Stream complete |
| `error` | `{"message": "..."}` | Any pipeline error |

## Production Notes

- **Swap LLM:** Replace `gemini-2.5-flash` with a local `ollama` model for 100% air-gapped operation.
- **Redis state:** Swap `MemorySaver` in `builder.py` with `AsyncRedisSaver` and the in-memory `session_store` with a Redis client.
- **Scale STT/TTS:** Extract `AudioService` into a gRPC microservice backed by GPU pods.
- **Auth:** Add a FastAPI `Depends` middleware that validates a JWT Bearer token before the SSE generator starts.
