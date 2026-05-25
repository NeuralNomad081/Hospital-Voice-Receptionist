# Voice AI Hospital Receptionist

A HIPAA-conscious, stateful Voice AI Hospital Receptionist. Patients interact via a modern, authenticated web interface. The backend features local speech processing, a custom LangGraph orchestration flow powered by **Gemini 2.5 Flash**, a vector database for policies RAG, SQL-backed appointment booking, and Google Calendar synchronization.

---

## 🏗️ Architecture & Data Flow

```
                                  +---------------------------------------+
                                  |      CLIENT TIER (HTML5/CSS3/JS)      |
                                  |   - Clerk Authentication (JWT token)  |
                                  |   - MediaRecorder (Audio Capture)     |
                                  |   - Web Audio API (Audio Playback)   |
                                  +------------------+--------------------+
                                                     |
                                                     | (Authenticated POST /api/converse)
                                                     v
                                  +---------------------------------------+
                                  |       API GATEWAY TIER (FastAPI)      |
                                  |   - Clerk JWT Verification Middleware |
                                  |   - Input Validation & Guardrails     |
                                  |   - SSE Streaming Response Generator  |
                                  +------------------+--------------------+
                                                     |
                                                     | (Raw Audio Bytes)
                                                     v
                                  +---------------------------------------+
                                  |   AUDIO PROCESSING (Local Execution)  |
                                  |   - STT: faster-whisper (CTranslate2) |
                                  |   - TTS: edge-tts (Sentence buffered) |
                                  +------------------+--------------------+
                                                     |
                                                     | (Transcribed Text)
                                                     v
                                  +---------------------------------------+
                                  |      ORCHESTRATION TIER (LangGraph)   |
                                  |   - State Management (MemorySaver)    |
                                  |   - Reasoning Node (Gemini 2.5 Flash) |
                                  |   - Conditional Routing to Tools      |
                                  +--------+---------------------+--------+
                                           |                     |
                            (Read/Write)   v                     v   (Vector Search)
                 +---------------------------+                 +---------------------------+
                 |     TRANSACTIONAL DATA     |                 |  UNSTRUCTURED DATA (RAG)  |
                 | - SQLite DB via SQLAlchemy|                 | - FAISS Vector Store      |
                 | - Google Calendar API Sync|                 | - Hospital Policy Text    |
                 +---------------------------+                 +---------------------------+
```

### Turn-by-Turn Sequence Flow
1. **Audio Capture**: The patient speaks into the browser. The client-side application captures a WebM/WAV audio blob via `MediaRecorder`.
2. **Ingress & Security**: The audio is POSTed to `/api/converse` along with a Clerk JWT Bearer token in the `Authorization` header.
3. **Validation**: The backend validates the authorization token, extracts the Clerk user identity (`patient_id`), and sanitizes the audio payload.
4. **Speech-to-Text**: The local `faster-whisper` engine transcribes the audio bytes to text directly in memory.
5. **Stateful Graph Execution**: The transcribed text is sent to the **LangGraph** workflow. 
   - **`chat` (Reasoning Node)**: Reconstructs the system prompt dynamically with the current date/time and invokes **Gemini 2.5 Flash**.
   - **`tools` (Execution Node)**: If the model requests tool execution, control is routed to the corresponding tool.
6. **Tool Operations**:
   - **FAQ & Information**: `search_hospital_policy` performs a FAISS RAG similarity search on hospital rules/hours.
   - **Local DB Transactions**: `check_availability` queries SQLite for open doctor slots. `book_appointment` writes new appointments locally.
   - **Google Calendar Sync**: Tools like `gcal_book_appointment`, `gcal_list_appointments`, `gcal_edit_appointment`, and `gcal_cancel_appointment` query and mutate events on Google Calendar for real-time synchronization.
7. **Response & Synthesizing**:
   - Once tool calls are finished, the graph routes back to the reasoning node to build the final response text.
   - The backend streams the text response sentence-by-sentence.
   - Each sentence is passed to `edge-tts` to generate synthesized speech bytes, which are base64-encoded and sent to the client via **Server-Sent Events (SSE)**.
8. **Playback**: The browser plays back the audio chunks sequentially using the Web Audio API.

---

## 🛠️ Tech Stack & Dependencies

- **Backend Framework**: FastAPI (Uvicorn server)
- **State Machine & Orchestration**: LangGraph, LangChain Community, `langchain-google-genai` (Gemini 2.5 Flash)
- **Local Speech-to-Text**: `faster-whisper` (CTranslate2 framework for CPU efficiency)
- **Local Text-to-Speech**: `edge-tts` (Highly natural Microsoft Cognitive Services voices)
- **Database**: SQLite (SQLAlchemy ORM)
- **Vector Search**: FAISS (in-memory, local caching)
- **Authentication**: Clerk JWT Verification (custom JWKS public keys validator)
- **Calendaring**: Google Calendar API (Service Account authentication)
- **Frontend**: Vanilla HTML5, CSS3 (Modern, premium styling, Glassmorphism, animations), and Javascript

---

## 📂 Project Structure

```
.
├── Architecture.md         # Detailed architectural documentation
├── README.md               # Quickstart and overview (this file)
├── app/
│   ├── __init__.py
│   ├── config.py           # Pydantic BaseSettings configuration (.env)
│   ├── main.py             # FastAPI App creation & lifespan management
│   ├── api/
│   │   ├── auth.py         # Clerk JWT validation and UserContext provider
│   │   └── routes.py       # Main API routes (/api/converse with SSE streaming)
│   ├── db/
│   │   ├── database.py     # SQLAlchemy DB engine and session creation
│   │   ├── models.py       # SQLAlchemy Models (Doctor, AppointmentSlot, Patient)
│   │   └── seed.py         # Autoseeding logic for doctors and appointment slots
│   ├── graph/
│   │   ├── builder.py      # LangGraph builder & MemorySaver checkpointer setup
│   │   ├── edges.py        # Graph conditional routing logic (should_use_tools)
│   │   ├── nodes.py        # Chat & tool invocation nodes
│   │   └── state.py        # TypedDict definition for AgentState
│   ├── services/
│   │   ├── audio_service.py# STT transcribing and TTS synthesising wrappers
│   │   ├── calendar_service.py # Google Calendar client and event mutations
│   │   └── session_store.py# User conversation tracking helper
│   └── tools/
│       ├── calendar_tools.py # LangChain @tool wrappers for Google Calendar
│       ├── db_tools.py     # LangChain @tool wrappers for SQLite DB access
│       └── rag_tool.py     # LangChain @tool wrappers for FAISS RAG index search
├── data/
│   ├── policies/           # Raw policy .txt files for vector ingestion
│   └── faiss_index/        # Auto-saved FAISS database files
├── frontend/               # Single-page client web app
│   ├── landing.html        # App landing page
│   ├── landing.css         # Styling for landing page
│   ├── landing.js          # JS scripts for landing flow
│   ├── index.html          # Main Web Receptionist interaction page
│   ├── style.css           # Premium styling sheet
│   └── app.js              # SSE client-side parser and MediaRecorder driver
├── scripts/
│   └── build_index.py      # Build or rebuild FAISS index from policy files
└── requirements.txt        # Backend dependencies
```



---

## 🔗 SSE Event Protocol

All streaming communication happens over a server-sent event (SSE) structure returned by `POST /api/converse`.

| Event Type | Payload Schema | Description |
|---|---|---|
| `status` | `{"message": "..."}` | General pipeline status updates (e.g., "Processing audio...") |
| `stt_result`| `{"transcript": "..."}` | Raw Whisper transcription output |
| `text_chunk`| `{"text": "..."}` | Part of the synthesized markdown response (sent per sentence) |
| `audio_chunk`| `{"audio": "<base64>", "fmt": "mp3"}`| Base64 encoded audio bytes for the corresponding sentence |
| `done` | `{"session_id": "..."}` | Signifies completion of the generation stream |
| `error` | `{"message": "..."}` | Errors in authentication, audio validation, or system runtimes |

---

## 🔒 Enterprise & Production Guidelines

1. **HIPAA & Biometrics**:
   - Local `faster-whisper` and `edge-tts` ensure voice biometric signatures are processed inside the local execution environment (RAM) and never uploaded to public clouds.
   - Text transcripts are sent to Google Gemini. In corporate deployments, you must sign a **Business Associate Agreement (BAA)** with Google Cloud, or transition to an air-gapped local LLM (e.g., Llama-3 running on vLLM).
2. **Horizontal Scaling**:
   - Separate the CPU/GPU bound components (STT/TTS services) into a dedicated gRPC microservice.
   - Replace `MemorySaver` in `builder.py` with an `AsyncRedisSaver` cluster to build stateless, scalable API gateways.
