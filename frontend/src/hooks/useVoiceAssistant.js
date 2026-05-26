'use client';

import { useState, useRef, useEffect, useCallback } from 'react';
import { useAuth } from '@clerk/nextjs';
import { useVAD } from './useVAD';

export function useVoiceAssistant() {
  const { getToken } = useAuth();

  const [status, setStatus] = useState('Ready');
  const [statusState, setStatusState] = useState(''); // '', 'busy', 'recording', 'error'
  const [transcript, setTranscript] = useState('');
  const [messages, setMessages] = useState([
    { role: 'ai', text: "Hello! I'm the City General Hospital AI receptionist. How can I help you today? You can ask me about department hours, available appointments, or hospital policies." }
  ]);
  const [isRecording, setIsRecording] = useState(false);
  const [isPlaying, setIsPlaying] = useState(false);
  const [isTyping, setIsTyping] = useState(false);
  const [isBusy, setIsBusy] = useState(false); // mic disabled during processing

  // VAD mode — off by default (privacy-friendly; user opts in)
  const [isVADMode, setIsVADMode] = useState(false);

  const mediaRecorderRef = useRef(null);
  const audioChunksRef = useRef([]);
  const audioQueueRef = useRef([]);
  const currentSourceRef = useRef(null);
  const currentAbortCtrlRef = useRef(null);
  const audioCtxRef = useRef(null);

  // Use a ref for isPlaying to avoid stale closures in audio callbacks
  const isPlayingRef = useRef(false);
  // Ref-based busy flag for use inside VAD callbacks (avoids stale closures)
  const isBusyRef = useRef(false);

  useEffect(() => {
    const SESSION_STORAGE_KEY = "voice_rx_session_id";
    let sid = localStorage.getItem(SESSION_STORAGE_KEY);
    if (!sid) {
      sid = crypto.randomUUID();
      localStorage.setItem(SESSION_STORAGE_KEY, sid);
    }
    return () => { stopAgentAudio(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const getAudioContext = () => {
    if (!audioCtxRef.current) {
      audioCtxRef.current = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (audioCtxRef.current.state === 'suspended') {
      audioCtxRef.current.resume();
    }
    return audioCtxRef.current;
  };

  const stopAgentAudio = () => {
    audioQueueRef.current = [];
    isPlayingRef.current = false;
    setIsPlaying(false);

    if (currentSourceRef.current) {
      try { currentSourceRef.current.stop(); } catch (_) {}
      currentSourceRef.current = null;
    }

    if (currentAbortCtrlRef.current) {
      currentAbortCtrlRef.current.abort();
      currentAbortCtrlRef.current = null;
    }

    setStatus('Ready');
    setStatusState('');
    setIsTyping(false);
  };

  // playNext uses refs to avoid stale closure problems
  const playNext = useCallback(async () => {
    if (audioQueueRef.current.length === 0) {
      isPlayingRef.current = false;
      currentSourceRef.current = null;
      setIsPlaying(false);
      setStatus('Ready');
      setStatusState('');
      return;
    }

    isPlayingRef.current = true;
    setIsPlaying(true);
    setStatus('Speaking…');
    setStatusState('busy');

    const raw = audioQueueRef.current.shift();
    const ctx = getAudioContext();
    try {
      if (ctx.state === 'suspended') await ctx.resume();
      const decoded = await ctx.decodeAudioData(raw);
      const src = ctx.createBufferSource();
      src.buffer = decoded;
      src.connect(ctx.destination);
      currentSourceRef.current = src;
      src.onended = () => {
        currentSourceRef.current = null;
        playNext();
      };
      src.start(0);
    } catch (err) {
      console.warn("Audio playback error:", err);
      currentSourceRef.current = null;
      playNext();
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const enqueueAudio = useCallback((base64Mp3) => {
    const binary = atob(base64Mp3);
    const buffer = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) buffer[i] = binary.charCodeAt(i);
    audioQueueRef.current.push(buffer.buffer);
    // Use the ref (not state) to avoid stale closure
    if (!isPlayingRef.current) playNext();
  }, [playNext]);

  const startRecording = async () => {
    if (isRecording || isBusy) return;

    // Barge-in: stop agent mid-sentence
    if (isPlayingRef.current || currentAbortCtrlRef.current) {
      stopAgentAudio();
    }

    // Unlock audio context on first user gesture
    getAudioContext();

    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setStatus('Mic blocked — allow access and reload');
      setStatusState('error');
      return;
    }

    audioChunksRef.current = [];
    const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
      ? "audio/webm;codecs=opus"
      : "audio/webm";

    const mediaRecorder = new MediaRecorder(stream, { mimeType });
    mediaRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) audioChunksRef.current.push(e.data);
    };
    mediaRecorder.start(100);
    mediaRecorderRef.current = mediaRecorder;

    setIsRecording(true);
    setStatus('Recording…');
    setStatusState('recording');
    setTranscript('');
  };

  const stopRecording = () => {
    if (!isRecording || !mediaRecorderRef.current) return;
    setIsRecording(false);
    setIsBusy(true); // disable mic button while processing
    isBusyRef.current = true;

    mediaRecorderRef.current.stop();
    mediaRecorderRef.current.stream.getTracks().forEach((t) => t.stop());
    setStatus('Processing…');
    setStatusState('busy');

    mediaRecorderRef.current.onstop = () => {
      const blob = new Blob(audioChunksRef.current, { type: mediaRecorderRef.current.mimeType });
      sendAudio(blob);
    };
  };

  const sendAudio = async (blob) => {
    const sessionId = localStorage.getItem("voice_rx_session_id");
    const formData = new FormData();
    formData.append("audio", blob, "recording.webm");
    formData.append("session_id", sessionId);

    currentAbortCtrlRef.current = new AbortController();

    // Allocate a stable ID for the AI response bubble
    const messageId = Date.now();
    let aiBubbleText = "";
    let aiBubbleAdded = false;

    try {
      const token = await getToken();
      const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
      const response = await fetch(`${apiUrl}/api/converse`, {
        method: "POST",
        headers: token ? { "Authorization": `Bearer ${token}` } : {},
        body: formData,
        signal: currentAbortCtrlRef.current.signal,
      });

      if (!response.ok) {
        const errText = await response.text().catch(() => `Status ${response.status}`);
        throw new Error(`Server error ${response.status}: ${errText}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      setIsTyping(true);

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop();

        for (const part of parts) {
          const lines = part.trim().split("\n");
          let eventType = "message";
          let dataStr = "";

          for (const line of lines) {
            if (line.startsWith("event:")) eventType = line.slice(6).trim();
            else if (line.startsWith("data:")) dataStr = line.slice(5).trim();
          }

          if (!dataStr) continue;
          let data;
          try { data = JSON.parse(dataStr); } catch { continue; }

          switch (eventType) {
            case "status":
              setStatus(data.message ?? "Processing…");
              setStatusState('busy');
              break;

            case "stt_result": {
              const userText = data.transcript ?? "";
              setTranscript(userText);
              setMessages(prev => [
                ...prev,
                { role: 'user', text: userText },
                { role: 'ai', text: '', id: messageId }
              ]);
              aiBubbleAdded = true;
              break;
            }

            case "text_chunk":
              setIsTyping(false);
              aiBubbleText += (aiBubbleText ? " " : "") + (data.text ?? "");
              if (!aiBubbleAdded) {
                setMessages(prev => [...prev, { role: 'ai', text: aiBubbleText, id: messageId }]);
                aiBubbleAdded = true;
              } else {
                setMessages(prev =>
                  prev.map(m => m.id === messageId ? { ...m, text: aiBubbleText } : m)
                );
              }
              break;

            case "audio_chunk":
              if (data.audio) enqueueAudio(data.audio);
              break;

            case "done":
              setIsTyping(false);
              setStatus('Ready');
              setStatusState('');
              break;

            case "error": {
              setIsTyping(false);
              const errMsg = data.message ?? "Something went wrong.";
              setMessages(prev => {
                const filtered = prev.filter(m => !(m.id === messageId && m.text === ''));
                return [...filtered, { role: 'ai', text: `⚠️ ${errMsg}` }];
              });
              setStatus('Error');
              setStatusState('error');
              break;
            }
          }
        }
      }
    } catch (err) {
      if (err.name === "AbortError") {
        setIsTyping(false);
        setMessages(prev => prev.filter(m => !(m.id === messageId && m.text === '')));
      } else {
        console.error("SSE error:", err);
        setIsTyping(false);
        setMessages(prev => {
          const filtered = prev.filter(m => !(m.id === messageId && m.text === ''));
          return [...filtered, { role: 'ai', text: `⚠️ ${err.message}` }];
        });
        setStatus('Error');
        setStatusState('error');
      }
    } finally {
      currentAbortCtrlRef.current = null;
      setIsBusy(false);
      isBusyRef.current = false;
    }
  };

  // ── VAD integration ───────────────────────────────────────────────────────

  const handleVADSpeechStart = useCallback(() => {
    // Barge-in: if AI is speaking, cut it off
    if (isPlayingRef.current || currentAbortCtrlRef.current) {
      stopAgentAudio();
    }
    setStatus('Listening…');
    setStatusState('recording');
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleVADSpeechEnd = useCallback((blob) => {
    setStatus('Processing…');
    setStatusState('busy');
    setIsBusy(true);
    isBusyRef.current = true;
    sendAudio(blob);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const { vadStatus, startVAD, stopVAD } = useVAD({
    onSpeechStart: handleVADSpeechStart,
    onSpeechEnd: handleVADSpeechEnd,
    isBusy: () => isBusyRef.current,
  });

  const toggleVADMode = useCallback(async () => {
    if (isVADMode) {
      await stopVAD();
      setIsVADMode(false);
      setStatus('Ready');
      setStatusState('');
    } else {
      // Unlock AudioContext on user gesture before starting VAD
      getAudioContext();
      setIsVADMode(true);
      await startVAD();
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isVADMode, startVAD, stopVAD]);

  const startNewSession = () => {
    if (!confirm("Start a new session? The current conversation history will be cleared.")) return;
    localStorage.removeItem("voice_rx_session_id");
    window.location.reload();
  };

  return {
    status,
    statusState,
    transcript,
    messages,
    isRecording,
    isPlaying,
    isTyping,
    isBusy,
    isVADMode,
    vadStatus,
    startRecording,
    stopRecording,
    toggleVADMode,
    startNewSession,
  };
}
