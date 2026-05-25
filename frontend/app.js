/**
 * app.js — Voice Receptionist Frontend
 *
 * Features:
 *  - Hold-to-record with MediaRecorder
 *  - POST multipart audio → SSE stream
 *  - Sentence-buffered audio queue via Web Audio API
 *  - Markdown → HTML rendering in chat bubbles
 *  - Barge-in: pressing mic while agent is speaking immediately stops audio + aborts SSE
 */

"use strict";

// ──────────────────────────────────────────────────────────────
// State
// ──────────────────────────────────────────────────────────────
let clerkReady = false;
let mediaRecorder      = null;
let audioChunks        = [];
let isRecording        = false;

// Session: persisted in localStorage so it survives page refresh
const SESSION_STORAGE_KEY = "voice_rx_session_id";
let sessionId = localStorage.getItem(SESSION_STORAGE_KEY);
if (!sessionId) {
  sessionId = crypto.randomUUID();
  localStorage.setItem(SESSION_STORAGE_KEY, sessionId);
}

// Audio playback state
let audioQueue         = [];        // Array<ArrayBuffer> waiting to play
let isPlaying          = false;
let currentSource      = null;      // Active AudioBufferSourceNode (so we can stop it)

// SSE / fetch state
let currentAbortCtrl   = null;      // AbortController for the active fetch

const audioCtx = new (window.AudioContext || window.webkitAudioContext)();

// ──────────────────────────────────────────────────────────────
// DOM refs
// ──────────────────────────────────────────────────────────────
const micBtn         = document.getElementById("mic-btn");
const statusBadge    = document.getElementById("status-badge");
const statusText     = document.getElementById("status-text");
const chatMessages   = document.getElementById("chat-messages");
const transcriptBox  = document.getElementById("transcript-box");
const transcriptText = document.getElementById("transcript-text");
const waveformRing   = document.getElementById("waveform-ring");
const hintText       = document.getElementById("hint-text");
const sessionClock   = document.getElementById("session-clock");
const newSessionBtn  = document.getElementById("new-session-btn");

// ──────────────────────────────────────────────────────────────
// Status helpers
// ──────────────────────────────────────────────────────────────
function setStatus(label, state = "") {
  statusText.textContent = label;
  statusBadge.className = `status-badge ${state}`;
}

// ──────────────────────────────────────────────────────────────
// Live clock (updates every second)
// ──────────────────────────────────────────────────────────────
function updateClock() {
  const now  = new Date();
  const date = now.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  const time = now.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  sessionClock.textContent = `${date}  •  ${time}`;
}
updateClock();
setInterval(updateClock, 1000);

// ──────────────────────────────────────────────────────────────
// Clerk Initialization
// ──────────────────────────────────────────────────────────────
window.addEventListener("load", async () => {
  if (!window.Clerk) {
    console.error("Clerk script not loaded");
    return;
  }

  await window.Clerk.load();
  clerkReady = true;

  const signInContainer = document.getElementById("sign-in-container");
  const appContent = document.getElementById("app-content");
  const userButtonDiv = document.getElementById("user-button");

  function showApp() {
    signInContainer.classList.remove("active");
    appContent.classList.remove("app-hidden");
    appContent.classList.add("app-visible");
    window.Clerk.mountUserButton(userButtonDiv);
  }

  function showSignIn() {
    appContent.classList.add("app-hidden");
    appContent.classList.remove("app-visible");
    signInContainer.classList.add("active");
    window.Clerk.mountSignIn(signInContainer);
  }

  if (window.Clerk.user) {
    showApp();
  } else {
    showSignIn();
  }

  // React to auth state changes (e.g. sign-out via user button)
  window.Clerk.addListener(({ user }) => {
    if (user) {
      showApp();
    } else {
      showSignIn();
    }
  });
});

// ──────────────────────────────────────────────────────────────
// New Session button
// ──────────────────────────────────────────────────────────────
newSessionBtn.addEventListener("click", () => {
  if (!confirm("Start a new session? The current conversation history will be cleared.")) return;
  localStorage.removeItem(SESSION_STORAGE_KEY);
  location.reload();
});

// ──────────────────────────────────────────────────────────────
// Markdown → HTML renderer (safe: escapes HTML first)
// ──────────────────────────────────────────────────────────────
function escapeHtml(str) {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdown(text) {
  let s = escapeHtml(text);

  // Headers
  s = s.replace(/^### (.+)$/gm, "<strong class='md-h3'>$1</strong>");
  s = s.replace(/^## (.+)$/gm,  "<strong class='md-h2'>$1</strong>");
  s = s.replace(/^# (.+)$/gm,   "<strong class='md-h1'>$1</strong>");

  // Bold + italic combinations
  s = s.replace(/\*\*\*(.+?)\*\*\*/g, "<strong><em>$1</em></strong>");
  s = s.replace(/\*\*(.+?)\*\*/g,     "<strong>$1</strong>");
  s = s.replace(/\*(.+?)\*/g,         "<em>$1</em>");

  // Inline code
  s = s.replace(/`(.+?)`/g, "<code>$1</code>");

  // Bullet list items → styled divs
  s = s.replace(/^[ \t]*[-*+] (.+)$/gm, "<div class='md-li'>$1</div>");

  // Numbered list items → styled divs
  s = s.replace(/^[ \t]*(\d+)\. (.+)$/gm, "<div class='md-li'><span class='md-num'>$1.</span> $2</div>");

  // Blockquotes
  s = s.replace(/^&gt; (.+)$/gm, "<div class='md-blockquote'>$1</div>");

  // Horizontal rules
  s = s.replace(/^[-*_]{3,}\s*$/gm, "<hr class='md-hr'>");

  // Newlines → <br>
  s = s.replace(/\n/g, "<br>");

  return s;
}

// ──────────────────────────────────────────────────────────────
// Chat helpers
// ──────────────────────────────────────────────────────────────
function appendMessage(role, htmlContent = "") {
  const div = document.createElement("div");
  div.className = `message message-${role}`;

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.setAttribute("aria-hidden", "true");
  avatar.textContent = role === "ai" ? "AI" : "You";

  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.innerHTML = htmlContent;

  div.appendChild(avatar);
  div.appendChild(bubble);
  chatMessages.appendChild(div);
  scrollChat();
  return bubble;
}

function scrollChat() {
  chatMessages.parentElement.scrollTop = chatMessages.parentElement.scrollHeight;
}

function showTypingIndicator() {
  const div = document.createElement("div");
  div.className = "message message-ai typing";
  div.id = "typing-indicator";

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.setAttribute("aria-hidden", "true");
  avatar.textContent = "AI";

  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.innerHTML = '<div class="typing-dots"><span></span><span></span><span></span></div>';

  div.appendChild(avatar);
  div.appendChild(bubble);
  chatMessages.appendChild(div);
  scrollChat();
}

function removeTypingIndicator() {
  const el = document.getElementById("typing-indicator");
  if (el) el.remove();
}

// ──────────────────────────────────────────────────────────────
// Audio playback queue  (supports barge-in via stopAgentAudio)
// ──────────────────────────────────────────────────────────────
function enqueueAudio(base64Mp3) {
  const binary = atob(base64Mp3);
  const buffer = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) buffer[i] = binary.charCodeAt(i);
  audioQueue.push(buffer.buffer);
  if (!isPlaying) playNext();
}

async function playNext() {
  if (audioQueue.length === 0) {
    isPlaying = false;
    currentSource = null;
    setStatus("Ready", "");
    return;
  }
  isPlaying = true;
  setStatus("Speaking…", "busy");

  const raw = audioQueue.shift();
  try {
    if (audioCtx.state === "suspended") await audioCtx.resume();

    const decoded = await audioCtx.decodeAudioData(raw);
    const src = audioCtx.createBufferSource();
    src.buffer = decoded;
    src.connect(audioCtx.destination);
    currentSource = src;
    src.onended = () => {
      currentSource = null;
      playNext();
    };
    src.start(0);
  } catch (err) {
    console.warn("Audio playback error:", err);
    currentSource = null;
    playNext();
  }
}

/**
 * Barge-in: immediately stop whatever the agent is saying.
 * Clears the queue, stops the active source, aborts the SSE fetch.
 */
function stopAgentAudio() {
  // Clear pending queue
  audioQueue = [];
  isPlaying  = false;

  // Stop the currently playing source node
  if (currentSource) {
    try { currentSource.stop(); } catch (_) {}
    currentSource = null;
  }

  // Abort the in-flight SSE fetch so the server stops sending chunks
  if (currentAbortCtrl) {
    currentAbortCtrl.abort();
    currentAbortCtrl = null;
  }

  setStatus("Ready", "");
}

// ──────────────────────────────────────────────────────────────
// Recording
// ──────────────────────────────────────────────────────────────
async function startRecording() {
  if (isRecording) return;

  // ── BARGE-IN: stop agent mid-sentence ────────────────────────
  if (isPlaying || currentAbortCtrl) {
    stopAgentAudio();
    removeTypingIndicator();
  }

  if (audioCtx.state === "suspended") audioCtx.resume();

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    setStatus("Mic blocked", "error");
    hintText.textContent = "Microphone access denied. Please allow mic access and reload.";
    return;
  }

  audioChunks = [];
  const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
    ? "audio/webm;codecs=opus"
    : "audio/webm";

  mediaRecorder = new MediaRecorder(stream, { mimeType });
  mediaRecorder.ondataavailable = (e) => {
    if (e.data.size > 0) audioChunks.push(e.data);
  };
  mediaRecorder.start(100);

  isRecording = true;
  micBtn.classList.add("is-recording");
  micBtn.setAttribute("aria-pressed", "true");
  micBtn.querySelector(".mic-label").textContent = "Recording…";
  waveformRing.classList.add("recording");
  setStatus("Recording…", "recording");
  transcriptBox.hidden = true;
}

function stopRecording() {
  if (!isRecording || !mediaRecorder) return;
  isRecording = false;

  mediaRecorder.stop();
  mediaRecorder.stream.getTracks().forEach((t) => t.stop());

  micBtn.classList.remove("is-recording");
  micBtn.setAttribute("aria-pressed", "false");
  micBtn.querySelector(".mic-label").textContent = "Processing…";
  micBtn.disabled = true;
  waveformRing.classList.remove("recording");
  setStatus("Processing…", "busy");

  mediaRecorder.onstop = () => {
    const blob = new Blob(audioChunks, { type: mediaRecorder.mimeType });
    sendAudio(blob);
  };
}

// ──────────────────────────────────────────────────────────────
// SSE streaming request
// ──────────────────────────────────────────────────────────────
async function sendAudio(blob) {
  const formData = new FormData();
  formData.append("audio", blob, "recording.webm");
  formData.append("session_id", sessionId);
  // patient_id is no longer needed in the frontend, the backend derives it from the token

  // Create an AbortController so barge-in can cancel mid-stream
  currentAbortCtrl = new AbortController();

  let aiBubble    = null;   // accumulate text in one bubble per turn
  let bubbleHtml  = "";     // raw markdown accumulator for display

  try {
    const token = window.Clerk && window.Clerk.session ? await window.Clerk.session.getToken() : null;
    
    const response = await fetch("/api/converse", {
      method: "POST",
      headers: token ? { "Authorization": `Bearer ${token}` } : {},
      body: formData,
      signal: currentAbortCtrl.signal,
    });

    if (!response.ok) throw new Error(`Server error: ${response.status}`);

    const reader  = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer    = "";

    showTypingIndicator();

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });

      const parts = buffer.split("\n\n");
      buffer = parts.pop();

      for (const part of parts) {
        const lines = part.trim().split("\n");
        let eventType = "message";
        let dataStr   = "";

        for (const line of lines) {
          if (line.startsWith("event:")) eventType = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr = line.slice(5).trim();
        }

        if (!dataStr) continue;
        let data;
        try { data = JSON.parse(dataStr); } catch { continue; }

        handleSSEEvent(eventType, data, {
          getAiBubble:  () => aiBubble,
          setAiBubble:  (b) => { aiBubble = b; },
          getBubbleHtml:  () => bubbleHtml,
          setBubbleHtml:  (h) => { bubbleHtml = h; },
        });
      }
    }
  } catch (err) {
    if (err.name === "AbortError") {
      // Barge-in: user intentionally interrupted — no error message needed
      removeTypingIndicator();
    } else {
      console.error("SSE error:", err);
      removeTypingIndicator();
      appendMessage("ai", `⚠️ ${escapeHtml(err.message)}`);
      setStatus("Error", "error");
    }
  } finally {
    currentAbortCtrl = null;
    resetMicButton();
  }
}

// ──────────────────────────────────────────────────────────────
// SSE event handler
// ──────────────────────────────────────────────────────────────
function handleSSEEvent(type, data, ctx) {
  switch (type) {
    case "status":
      setStatus(data.message ?? "Processing…", "busy");
      break;

    case "stt_result":
      transcriptText.textContent = data.transcript ?? "";
      transcriptBox.hidden = false;
      appendMessage("user", escapeHtml(data.transcript ?? ""));
      break;

    case "text_chunk": {
      removeTypingIndicator();
      // Accumulate markdown and re-render the whole bubble on each chunk
      const newHtml = ctx.getBubbleHtml() + (ctx.getBubbleHtml() ? " " : "") + (data.text ?? "");
      ctx.setBubbleHtml(newHtml);

      if (!ctx.getAiBubble()) {
        ctx.setAiBubble(appendMessage("ai", ""));
      }
      ctx.getAiBubble().innerHTML = renderMarkdown(newHtml);
      scrollChat();
      break;
    }

    case "audio_chunk":
      if (data.audio) enqueueAudio(data.audio);
      break;

    case "done":
      setStatus("Ready", "");
      break;

    case "error":
      removeTypingIndicator();
      appendMessage("ai", `⚠️ ${escapeHtml(data.message ?? "Something went wrong.")}`);
      setStatus("Error", "error");
      break;
  }
}

// ──────────────────────────────────────────────────────────────
// Reset mic button after a turn
// ──────────────────────────────────────────────────────────────
function resetMicButton() {
  micBtn.disabled = false;
  micBtn.querySelector(".mic-label").textContent = "Hold to Speak";
}

// ──────────────────────────────────────────────────────────────
// Event listeners
// ──────────────────────────────────────────────────────────────
micBtn.addEventListener("pointerdown", (e) => { e.preventDefault(); startRecording(); });
micBtn.addEventListener("pointerup",   stopRecording);
micBtn.addEventListener("pointerleave", () => { if (isRecording) stopRecording(); });

micBtn.addEventListener("keydown", (e) => {
  if ((e.key === " " || e.key === "Enter") && !isRecording) { e.preventDefault(); startRecording(); }
});
micBtn.addEventListener("keyup", (e) => {
  if ((e.key === " " || e.key === "Enter") && isRecording) { e.preventDefault(); stopRecording(); }
});
