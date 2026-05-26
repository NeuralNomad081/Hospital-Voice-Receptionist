# **Comprehensive System Architecture: Scalable Voice AI Receptionist**

## **1\. Executive Summary & System Context**

This document defines the architecture for a Voice-Modal AI Hospital Receptionist. The system is designed to handle inbound patient inquiries, retrieve hospital policies via a Vector RAG pipeline, and execute transactional tasks (like booking appointments) via database tools.

To ensure strict HIPAA compliance, low latency, and deterministic reasoning, the architecture leverages a hybrid approach:
* **Local browser-side Voice Activity Detection (VAD)** using Silero VAD (`@ricky0123/vad-web`) to dynamically detect speech start/stop, converting client-side PCM audio to WAV blobs without constant streaming of silence.
* **LangGraph state machines** for controlled LLM orchestration, featuring a memory-optimizing **Sliding Window Pruner** to limit context window growth by summarizing older turns into a rolling `chat_summary` and keeping only the last 4 exchange pairs in raw context.
* **Local audio processing** (STT/TTS on the backend) to keep voice biometrics local.
* **Server-Sent Events (SSE)** to stream audio and text back to the client natively.

---

## **2\. Detailed Architecture Diagram**

=============================================================================================  
                              CLIENT TIER (Browser / Mobile)  
=============================================================================================  
  [ Microphone Capture ] ──> [ Silero VAD (ONNX/WASM) ] ──> [ Float32 PCM -> 16kHz WAV Blob ]
           │                                                                    │
           ▲ (Web Audio Playback)                                               ▼
           └─────────────────── [ Audio Player (WAV Chunks) ] ◄─── (Base64 SSE) ┘  
                                                                                
=============================================================================================  
                              API GATEWAY TIER (FastAPI)  
=============================================================================================  
                +----------------- POST /api/converse -----------------+  
                | - Pydantic Request Validation                        |  
                | - Clerk JWT Authentication Verification             |  
                | - SSE StreamingResponse Generator                    |  
                +------------------------------------------------------+  
                     | (Audio Bytes)                             ^ (Text + Base64 Audio)
                     v                                           |  
=============================================================================================  
                            SERVICE & ORCHESTRATION TIER  
=============================================================================================  
+------------------------------+             +----------------------------------------------+  
|    Audio Processing Service  |             |      LangGraph Orchestrator (The Brain)      |  
|------------------------------|             |----------------------------------------------|  
| 1. STT (faster-whisper)      | ──> Text ──>| 1. State Manager (In-Memory Checkpointer)    |  
|    (Runs local CTranslate2)  |             | 2. Prune Node (Sliding Window & Summary)     |  
|                              |             | 3. Chat Node (Gemini 2.5 Flash + Tools)      |  
| 2. TTS (edge-tts / Piper)    | ◄── Text ◄──| 4. Router (Conditional Edges)                |  
|    (Generates WAV bytes)     |             +----------------------------------------------+  
+------------------------------+                                   |                 |  
                                                                   v                 v  
=============================================================================================  
                                DATA & TOOLS TIER  
=============================================================================================  
                                      +--------------------+  +-------------------------+  
                                      | Transactional Data |  | Unstructured Data (RAG) |  
                                      |--------------------|  |-------------------------|  
                                      | - SQLAlchemy ORM   |  | - FAISS Vector Store    |  
                                      | - SQLite Database  |  | - Google Calendar Sync  |  
                                      | (Doctors, Slots)   |  | (Hospital Policies)     |  
                                      +--------------------+  +-------------------------+

---

## **3\. Component Deep Dive**

### **3.1. Client / Frontend Integration & Voice Activity Detection (VAD)**

* **Responsibility:** Capture user audio, detect when the user starts/stops speaking, transmit recorded speech to the backend, and play streaming responses.  
* **Mechanism:**
  * **Silero VAD (`@ricky0123/vad-web`):** Executes locally in the browser via WebAssembly (ONNX Runtime Web), fetching `silero_vad_v5.onnx` and supporting worklets from the `/public/vad/` directory.
  * **Multi-threading/SharedArrayBuffer:** Requires security headers (COOP: `same-origin`, COEP: `require-corp`) configured in Next.js to unlock browser multi-threading capabilities.
  * **Audio Pipeline:** Converts Float32 PCM (16kHz mono) captured by the microphone directly to Int16 WAV files on the client side, then triggers a POST request to `/api/converse` automatically when speech ceases.
  * **Barge-in Support:** Instantly interrupts and clears the playback queue of any ongoing AI response if the patient starts speaking mid-sentence.

### **3.2. Voice Gateway (FastAPI)**

* **Responsibility:** Network ingress/egress, JWT verification, session management, and stream formatting.  
* **Mechanism:**  
  * Accepts multipart/form-data containing the WAV audio file and patient context.  
  * Initiates an async generator function (`event_generator`).  
  * Yields structured Server-Sent Events (SSE): `status`, `stt_result`, `text_chunk`, `audio_chunk`, `done`, or `error`.

### **3.3. Audio Processing Service**

* **Responsibility:** Converting audio to text and text to audio.  
* **STT (Speech-to-Text):** Uses `faster-whisper` based on CTranslate2, allowing it to run highly efficiently on a CPU. Keeps patient voice data completely local.  
* **TTS (Text-to-Speech):** Uses `edge-tts` (Microsoft Cognitive Services) with buffered sentence splitting to produce natural prosody and intonation.

### **3.4. Orchestration Engine (LangGraph)**

* **Responsibility:** Stateful, predictable conversation routing and message pruning.  
* **Graph Topology:** `START ──> prune ──> chat ──> [should_use_tools] ──> tools ──> prune (loop back to chat)`
* **Memory Pruning Node (`prune`):**
  * Invoked before the LLM node (`chat`) to enforce context limits.
  * If the history exceeds a threshold (e.g., more than `KEEP_LAST_N * 2 + PRUNE_BUFFER` messages), the oldest turns are evicted using LangGraph's `RemoveMessage` construct.
  * The evicted messages are condensed into a rolling bullet-point text summary via a lightweight LLM call (Gemini 2.5 Flash).
  * This summary is saved in `chat_summary` and prepended to the system prompt in subsequent turns as authorative history context.

### **3.5. Tools & Data Layer**

* **RAG Pipeline:** Utilizes FAISS for in-memory vector search on hospital policies.
* **Database & Calendar Tools:** Functions simulating CRUD operations for local SQLite tables and bidirectional synchronization with the Google Calendar API (Service Account credentials).

---

## **4\. Sequence Diagram (Data Flow)**

1. **User Speaks:** Browser local VAD detects speech start, starts recording, and detects speech end.
2. **Audio Conversion:** Client packages Float32 PCM to 16kHz Mono WAV, and POSTs the payload to `/api/converse`.
3. **STT Processing:** FastAPI passes WAV bytes to `AudioService.process_stt`.
4. **Graph Invocation:** Transcribed text is appended to the `AgentState` and passed to the compiled graph.
5. **Memory Pruning:** The `prune` node checks message lengths. If too long, it evicts old messages and updates `chat_summary`.
6. **LLM Reasoning (`chat` node):** Gemini 2.5 Flash processes the state (including system prompt + `chat_summary` + recent messages) and returns a text response or tool calls.
7. **Tool Routing:** If tool calls exist, control routes to `tools` (e.g., query doctor availability, book local database slot, write Google Calendar event). After tools execute, control loops back through the `prune` node to the `chat` node.
8. **Sentence Buffering & Streaming:** The text response is split into sentences. Each sentence is converted to audio via `edge-tts` and streamed as Base64-encoded audio chunks via SSE.
9. **Playback:** The browser receives SSE chunks and plays them back sequentially.

---

## **5\. State Management & Data Schemas**

```python
from typing import Annotated, TypedDict
from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

class AgentState(TypedDict):
    # add_messages reducer supports both appending and selective removal via RemoveMessage(id=...)
    messages: Annotated[list[BaseMessage], add_messages]
      
    # Classified intent: "FAQ" | "BOOKING" | "EMERGENCY" | None
    intent: str | None
      
    # Track gathered variables required for booking
    patient_id: str | None
    target_specialty: str | None
    booking_status: str | None
    
    # In-memory buffer of audio bytes generated per turn
    audio_chunks: list[bytes]
    
    # Rolling summary of pruned (evicted) conversation context
    chat_summary: str
```

---

## **6\. Enterprise Considerations (Scalability, Security, & Observability)**

### **6.1. HIPAA & Security**
* **Data Minimization:** Patient audio is processed in RAM by local STT/TTS and immediately discarded.
* **LLM Cloud Usage:** Transcripts sent to Gemini require a BAA (Business Associate Agreement) with Google Cloud in production, or transition to a locally hosted LLM using vLLM.

### **6.2. Scalability**
* **Decoupling:** CPU/GPU bound components (STT/TTS) can be separated into dedicated gRPC/HTTP microservices.
* **State Persistence:** Replace `MemorySaver` checkpointer with `AsyncRedisSaver` cluster to make the FastAPI gateway completely stateless.

### **6.3. Observability**
* **Trace Analytics:** Integrate LangSmith or OpenTelemetry to trace each graph node's latency and outputs.