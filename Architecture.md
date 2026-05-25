# **Comprehensive System Architecture: Scalable Voice AI Receptionist**

## **1\. Executive Summary & System Context**

This document defines the architecture for a Voice-Modal AI Hospital Receptionist. The system is designed to handle inbound patient inquiries, retrieve hospital policies via a Vector RAG pipeline, and execute transactional tasks (like booking appointments) via database tools.

To ensure strict HIPAA compliance, low latency, and deterministic reasoning, the architecture leverages a hybrid approach: **Local execution for audio processing** (STT/TTS) to keep biometric data off the cloud, and **LangGraph state machines** for controlled LLM orchestration. Data transport relies on **Server-Sent Events (SSE)** to stream audio back to the client natively.

## **2\. Detailed Architecture Diagram**

\=============================================================================================  
                              CLIENT TIER (Browser / Mobile)  
\=============================================================================================  
  \[ Microphone Capture (MediaRecorder) \]            \[ Audio Player (Web Audio API) \]  
                | (Blob)                                         ^ (Base64 Audio Chunks)  
                v                                                |  
\=============================================================================================  
                              API GATEWAY TIER (FastAPI)  
\=============================================================================================  
                \+----------------- POST /api/converse \-----------------+  
                | \- Pydantic Request Validation                        |  
                | \- Auth / JWT Verification (Mocked)                   |  
                | \- SSE StreamingResponse Generator                    |  
                \+------------------------------------------------------+  
                     | (Audio Bytes)                             ^ (Text \+ Base64 Audio)  
                     v                                           |  
\=============================================================================================  
                            SERVICE & ORCHESTRATION TIER  
\=============================================================================================  
\+------------------------------+             \+----------------------------------------------+  
|    Audio Processing Service  |             |      LangGraph Orchestrator (The Brain)      |  
|------------------------------|             |----------------------------------------------|  
| 1\. STT (faster-whisper)      | \--\> Text \-\> | 1\. State Manager (In-Memory/Redis)           |  
|    (Runs local CTranslate2)  |             | 2\. LLM Node (GPT-4o)                         |  
|                              |             | 3\. Router (Conditional Edges)                |  
| 2\. TTS (edge-tts / Piper)    | \<- Text \<-- | 4\. Sentence Chunking Buffer                  |  
|    (Generates WAV bytes)     |             \+----------------------------------------------+  
\+------------------------------+                   |                 |  
                                                   v                 v  
\=============================================================================================  
                                DATA & TOOLS TIER  
\=============================================================================================  
                                      \+--------------------+  \+-------------------------+  
                                      | Transactional Data |  | Unstructured Data (RAG) |  
                                      |--------------------|  |-------------------------|  
                                      | \- SQLAlchemy ORM   |  | \- FAISS Vector Store    |  
                                      | \- SQLite / Postgres|  | \- OpenAI Embeddings     |  
                                      | (Doctors, Slots)   |  | (Hospital Policies)     |  
                                      \+--------------------+  \+-------------------------+

## **3\. Component Deep Dive**

### **3.1. Client / Frontend Integration**

* **Responsibility:** Capture user audio, transmit it to the backend, and play streaming responses.  
* **Mechanism:** Uses standard HTML5 MediaRecorder. When the user stops speaking, the audio Blob is sent via a FormData POST request. The client then reads the response using the fetch API stream reader, parsing \\n\\n delimited Server-Sent Events.

### **3.2. Voice Gateway (FastAPI)**

* **Responsibility:** Network ingress/egress, session management, and stream formatting.  
* **Mechanism:**  
  * Accepts multipart/form-data (audio file \+ user context).  
  * Initiates an async generator function (event\_generator).  
  * Yields specific event types: event: status, event: stt\_result, event: text\_chunk, and event: audio\_chunk.

### **3.3. Audio Processing Service (Microservice Ready)**

* **Responsibility:** Converting audio to text and text to audio.  
* **STT (Speech-to-Text):** Uses faster-whisper. It relies on CTranslate2, allowing it to run highly efficiently on a CPU. It keeps patient voice data completely local.  
* **TTS (Text-to-Speech):** Uses edge-tts (or local Piper for total offline capability). Crucially, the TTS engine is fed *buffered sentences*, not single words, ensuring natural prosody and intonation.

### **3.4. Orchestration Engine (LangGraph)**

* **Responsibility:** Stateful, predictable conversation routing.  
* **Mechanism:** A directed cyclical graph.  
  * **State Schema:** Strictly typed using Python TypedDict.  
  * **Nodes:** Python functions representing actions (e.g., chat\_node, tool\_node).  
  * **Edges:** Logic determining the next step based on the LLM's output (e.g., if tool\_calls exist \-\> route to tools; else \-\> route to END).

### **3.5. Tools & Data Layer**

* **RAG Pipeline:** Utilizes FAISS for in-memory vector search. Documents are chunked and embedded. The LLM accesses this via a @tool named search\_hospital\_policy.  
* **Database Tools:** Functions simulating CRUD operations for hospital systems (e.g., check\_availability, book\_appointment).

## **4\. Sequence Diagram (Data Flow)**

1. **User Speaks:** Client records 3 seconds of audio.  
2. **Ingress:** Client POSTs audio to /api/converse.  
3. **STT Processing:** FastAPI passes bytes to AudioService.process\_stt.  
4. **Graph Invocation:** Transcribed text ("Is cardiology open?") is appended to AgentState and passed to app\_graph.  
5. **LLM Reasoning:** GPT-4o processes state. Decides to call search\_hospital\_policy tool.  
6. **Tool Execution:** RAG tool queries FAISS, returns "Cardiology is open 9 AM \- 5 PM".  
7. **LLM Generation:** LLM generates final text: *"Yes, cardiology is open until 5 PM. Would you like to book an appointment?"*  
8. **Sentence Buffering:** The backend splits the text into two sentences.  
9. **Streaming Out:**  
   * Sentence 1 goes to TTS \-\> yields Base64 Audio via SSE.  
   * Client instantly plays Sentence 1\.  
   * Meanwhile, Sentence 2 goes to TTS \-\> yields Base64 Audio via SSE.  
   * Client plays Sentence 2 seamlessly.

## **5\. State Management & Data Schemas**

To ensure predictability, the graph relies on a strict schema.

from typing import Annotated, Sequence, TypedDict  
from langchain\_core.messages import BaseMessage  
import operator

class AgentState(TypedDict):  
    \# Operator.add ensures messages are appended, not overwritten  
    messages: Annotated\[Sequence\[BaseMessage\], operator.add\]  
      
    \# Track the extracted intent (e.g., "FAQ", "BOOKING", "EMERGENCY")  
    intent: str | None  
      
    \# Track gathered variables required for booking  
    patient\_id: str  
    target\_specialty: str | None  
    booking\_status: str | None

## **6\. Enterprise Considerations (Scalability, Security, & Observability)**

### **6.1. HIPAA & Security**

* **Data Minimization:** Patient audio is processed in RAM by local STT/TTS and immediately discarded. It is never saved to disk and never sent to a cloud provider.  
* **LLM Cloud Usage:** The transcribed text *is* sent to OpenAI. In a production environment, this requires signing a **BAA (Business Associate Agreement)** with OpenAI or Microsoft Azure. Alternatively, swap GPT-4o with a locally hosted Llama-3-8B-Instruct model using vLLM for a 100% air-gapped system.

### **6.2. Scalability (Handling 10k Concurrent Calls)**

* **Decoupling:** In this POC, everything runs in one FastAPI process. For production, the Audio Processing Service must be separated into a distinct gRPC microservice backed by GPU-enabled Kubernetes pods, as audio processing is heavily CPU/GPU bound, whereas the FastAPI/LangGraph gateway is highly I/O bound.  
* **Stateless Gateway:** The FastAPI SSE connections are lightweight. State (AgentState) should be offloaded to a **Redis** cluster, allowing any load-balanced FastAPI pod to pick up the next turn of the conversation.

### **6.3. Observability**

* All LangGraph executions should be wrapped with **LangSmith** or **OpenTelemetry**. Because LangGraph executes in discrete nodes, we can emit a trace for every step (Routing \-\> Tool Call \-\> Vector Search \-\> LLM Gen), allowing developers to pinpoint exactly where latency spikes or hallucinations occur.