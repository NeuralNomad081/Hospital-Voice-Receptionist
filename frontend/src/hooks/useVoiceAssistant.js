'use client';

import { useState, useRef, useEffect, useCallback } from 'react';
import { getToken } from '@/lib/auth';
import { useVAD } from './useVAD';
import { fetchEventSource } from '@microsoft/fetch-event-source';

// Single source of truth for the backend URL. Throws early at startup
// rather than silently 404ing every request.
const API_URL = process.env.NEXT_PUBLIC_API_URL;

export function useVoiceAssistant() {

  const [status, setStatus] = useState('Ready');
  const [statusState, setStatusState] = useState('');
  const [transcript, setTranscript] = useState('');
  const [messages, setMessages] = useState([]);
  const [isRecording, setIsRecording] = useState(false);
  const [isPlaying, setIsPlaying] = useState(false);
  const [isTyping, setIsTyping] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [isVADMode, setIsVADMode] = useState(false);

  const mediaRecorderRef = useRef(null);
  const audioChunksRef = useRef([]);
  const audioQueueRef = useRef([]);
  const currentSourceRef = useRef(null);
  const audioCtxRef = useRef(null);

  // Per-turn SSE abort handle (lets stopAgentAudio + unmount cancel an in-flight turn).
  const turnAbortRef = useRef(null);

  const isPlayingRef = useRef(false);
  const playGenRef = useRef(0);
  const isBusyRef = useRef(false);

  // Session token from sign-in; read fresh each request.
  const fetchFreshToken = useCallback(async () => {
    const t = getToken();
    if (!t) throw new Error('Not signed in.');
    return t;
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

  const stopAgentAudio = useCallback(() => {
    playGenRef.current += 1; // a clip still decoding sees this and doesn't play
    audioQueueRef.current = [];
    isPlayingRef.current = false;
    setIsPlaying(false);

    if (currentSourceRef.current) {
      try { currentSourceRef.current.stop(); } catch (_) {}
      currentSourceRef.current = null;
    }

    if (turnAbortRef.current) {
      try { turnAbortRef.current.abort(); } catch (_) {}
      turnAbortRef.current = null;
    }

    setStatus('Ready');
    setStatusState('');
    setIsTyping(false);
  }, []);

  // Plays queued clips one after another. `step` calls itself when a clip ends.
  const playNext = useCallback(() => {
    const step = async () => {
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
      const gen = playGenRef.current;
      try {
        if (ctx.state === 'suspended') await ctx.resume();
        const decoded = await ctx.decodeAudioData(raw);
        if (gen !== playGenRef.current) return; // stopped while decoding
        const src = ctx.createBufferSource();
        src.buffer = decoded;
        src.connect(ctx.destination);
        currentSourceRef.current = src;
        src.onended = () => {
          currentSourceRef.current = null;
          step();
        };
        src.start(0);
      } catch (err) {
        console.warn('Audio playback error:', err);
        currentSourceRef.current = null;
        step();
      }
    };
    return step();
  }, []);

  const enqueueAudio = useCallback((base64Mp3) => {
    const binary = atob(base64Mp3);
    const buffer = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) buffer[i] = binary.charCodeAt(i);
    audioQueueRef.current.push(buffer.buffer);
    if (!isPlayingRef.current) playNext();
  }, [playNext]);

  // Bootstrap: fetch history + greeting on mount.
  useEffect(() => {
    let mounted = true;

    if (!API_URL) {
      console.error('NEXT_PUBLIC_API_URL is not set.');
      return;
    }

    const unlockAudio = () => {
      const ctx = getAudioContext();
      if (ctx.state === 'suspended') {
        ctx.resume().then(() => {
          if (audioQueueRef.current.length > 0 && !isPlayingRef.current) playNext();
        }).catch((e) => console.warn('Failed to resume AudioContext', e));
      } else if (audioQueueRef.current.length > 0 && !isPlayingRef.current) {
        playNext();
      }
      document.removeEventListener('click', unlockAudio);
      document.removeEventListener('keydown', unlockAudio);
    };
    document.addEventListener('click', unlockAudio);
    document.addEventListener('keydown', unlockAudio);

    const SESSION_STORAGE_KEY = 'voice_rx_session_id';
    let sid = localStorage.getItem(SESSION_STORAGE_KEY);
    if (!sid || sid.length < 8) {
      sid = crypto.randomUUID();
      localStorage.setItem(SESSION_STORAGE_KEY, sid);
    }

    (async () => {
      try {
        const token = await fetchFreshToken();
        if (!mounted) return;

        const histRes = await fetch(`${API_URL}/api/history?session_id=${sid}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!mounted) return;

        if (histRes.ok) {
          const data = await histRes.json();
          if (data.messages && data.messages.length > 0) {
            setMessages(data.messages);
            return; // skip greeting on resume
          }
        }

        setMessages([{
          role: 'ai',
          text: "Hi! I'm your assistant. Ask me what's on your calendar, or to book, move or cancel something.",
        }]);

        const greetRes = await fetch(`${API_URL}/api/greet`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!mounted) return;
        if (greetRes.ok) {
          const greetData = await greetRes.json();
          if (greetData.audio) enqueueAudio(greetData.audio);
        }
      } catch (err) {
        console.error('Bootstrap failed:', err);
      }
    })();

    return () => {
      mounted = false;
      document.removeEventListener('click', unlockAudio);
      document.removeEventListener('keydown', unlockAudio);
      stopAgentAudio();
      if (audioCtxRef.current) {
        try { audioCtxRef.current.close(); } catch (_) {}
        audioCtxRef.current = null;
      }
    };
  }, [fetchFreshToken, enqueueAudio, playNext, stopAgentAudio]);

  // Drive a single conversation turn over inline SSE on POST /converse.
  const runTurn = useCallback(async (blob, ext = 'webm') => {
    const sid = localStorage.getItem('voice_rx_session_id');
    if (!API_URL || !sid) {
      setStatus('Not configured');
      setStatusState('error');
      return;
    }

    // Cancel any in-flight turn before starting a new one.
    if (turnAbortRef.current) {
      try { turnAbortRef.current.abort(); } catch (_) {}
    }
    const abort = new AbortController();
    turnAbortRef.current = abort;

    let aiBubbleText = '';
    let aiBubbleAdded = false;
    let messageId = null;

    const fd = new FormData();
    fd.append('audio', blob, `recording.${ext}`);
    fd.append('session_id', sid);

    try {
      setIsTyping(true);

      // Read the token each turn: it may have been cleared by signing out in another tab.
      const token = await fetchFreshToken();

      await fetchEventSource(`${API_URL}/api/converse`, {
        method: 'POST',
        body: fd,
        headers: { Authorization: `Bearer ${token}` },
        signal: abort.signal,
        openWhenHidden: true,
        async onopen(response) {
          if (!response.ok) {
            const errText = await response.text().catch(() => `Status ${response.status}`);
            throw new Error(`Server error ${response.status}: ${errText}`);
          }
        },
        onmessage(ev) {
          if (!ev.data) return;
          let data;
          try { data = JSON.parse(ev.data); } catch { return; }

          switch (ev.event) {
            case 'status':
              setStatus(data.message ?? 'Processing…');
              setStatusState('busy');
              break;
            case 'stt_result': {
              const userText = data.transcript ?? '';
              setTranscript(userText);
              messageId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
              aiBubbleText = '';
              aiBubbleAdded = true;
              setMessages((prev) => [
                ...prev,
                { role: 'user', text: userText },
                { role: 'ai', text: '', id: messageId },
              ]);
              break;
            }
            case 'text_chunk':
              setIsTyping(false);
              aiBubbleText += (aiBubbleText ? ' ' : '') + (data.text ?? '');
              if (!aiBubbleAdded) {
                messageId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
                setMessages((prev) => [...prev, { role: 'ai', text: aiBubbleText, id: messageId }]);
                aiBubbleAdded = true;
              } else {
                const idAtClose = messageId;
                const textAtClose = aiBubbleText;
                setMessages((prev) => prev.map((m) => (m.id === idAtClose ? { ...m, text: textAtClose } : m)));
              }
              break;
            case 'audio_chunk':
              if (data.audio) enqueueAudio(data.audio);
              break;
            case 'done':
              setIsTyping(false);
              setStatus('Ready');
              setStatusState('');
              aiBubbleAdded = false;
              break;
            case 'error': {
              setIsTyping(false);
              const errMsg = data.message ?? 'Something went wrong.';
              const idAtClose = messageId;
              setMessages((prev) => {
                const filtered = prev.filter((m) => !(m.id === idAtClose && m.text === ''));
                return [...filtered, { role: 'ai', text: `⚠️ ${errMsg}` }];
              });
              setStatus('Error');
              setStatusState('error');
              aiBubbleAdded = false;
              break;
            }
          }
        },
        onerror(err) {
          // Throw to halt fetchEventSource auto-retry — turn is over.
          throw err;
        },
        onclose() {
          /* end of turn */
        },
      });
    } catch (err) {
      if (err?.name === 'AbortError') return;
      console.error('Turn failed:', err);
      setStatus('Error');
      setStatusState('error');
      setMessages((prev) => [...prev, { role: 'ai', text: `⚠️ Network error. Please try again.` }]);
    } finally {
      setIsBusy(false);
      isBusyRef.current = false;
      setIsTyping(false);
      if (turnAbortRef.current === abort) turnAbortRef.current = null;
    }
  }, [fetchFreshToken, enqueueAudio]);

  const startRecording = async () => {
    if (isRecording || isBusy) return;
    if (isPlayingRef.current) stopAgentAudio();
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
    const supportedTypes = [
      'audio/webm;codecs=opus',
      'audio/ogg;codecs=opus',
      'audio/webm',
      'audio/ogg',
      'audio/mp4',
    ];
    const mimeType = supportedTypes.find((t) => MediaRecorder.isTypeSupported(t)) || '';
    const mediaRecorder = new MediaRecorder(stream, { mimeType, audioBitsPerSecond: 24000 });
    mediaRecorder.ondataavailable = (e) => { if (e.data.size > 0) audioChunksRef.current.push(e.data); };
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
    setIsBusy(true);
    isBusyRef.current = true;

    const recorder = mediaRecorderRef.current;
    recorder.onstop = () => {
      const mime = recorder.mimeType || 'audio/webm';
      let ext = 'webm';
      if (mime.includes('ogg')) ext = 'ogg';
      else if (mime.includes('mp4')) ext = 'm4a';
      const blob = new Blob(audioChunksRef.current, { type: mime });
      runTurn(blob, ext);
    };

    try { recorder.stop(); } catch (e) { console.warn('recorder.stop failed', e); }
    try { recorder.stream.getTracks().forEach((t) => t.stop()); } catch (_) {}

    setStatus('Processing…');
    setStatusState('busy');
  };

  const handleVADSpeechStart = useCallback(() => {
    if (isPlayingRef.current) stopAgentAudio();
    setStatus('Listening…');
    setStatusState('recording');
  }, [stopAgentAudio]);

  const handleVADSpeechEnd = useCallback((blob) => {
    setStatus('Processing…');
    setStatusState('busy');
    setIsBusy(true);
    isBusyRef.current = true;
    runTurn(blob, 'wav');
  }, [runTurn]);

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
      getAudioContext();
      setIsVADMode(true);
      await startVAD();
    }
  }, [isVADMode, startVAD, stopVAD]);

  const startNewSession = () => {
    if (!confirm('Start a new session? The current conversation history will be cleared.')) return;
    localStorage.removeItem('voice_rx_session_id');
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
