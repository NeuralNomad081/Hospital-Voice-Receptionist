'use client';

import { useVoiceAssistant } from '../../hooks/useVoiceAssistant';
import RequireSignIn from '@/components/RequireSignIn';
import { signOut } from '@/lib/auth';
import Link from 'next/link';
import { Fragment, useEffect, useRef, useState } from 'react';

// XSS-safe renderer.
// We never inject raw HTML. Markdown is parsed to a tiny AST of allowed nodes
// and rendered as React elements. Inline emphasis is recognised; block-level
// headings / lists / quotes / hr are intentionally rendered as plain text
// to keep the surface minimal (the agent rarely needs them).
function renderText(text) {
  if (!text) return null;
  const inline = (str, keyPrefix) => {
    // Tokenise inline emphasis: **bold**, *italic*, `code`.
    // Greedy match that handles non-overlapping tokens only.
    const tokens = [];
    const re = /(\*\*\*(.+?)\*\*\*)|(\*\*(.+?)\*\*)|(\*(.+?)\*)|(`(.+?)`)/g;
    let lastIndex = 0;
    let match;
    let idx = 0;
    while ((match = re.exec(str)) !== null) {
      if (match.index > lastIndex) {
        tokens.push(str.slice(lastIndex, match.index));
      }
      if (match[2] !== undefined) {
        tokens.push(<strong key={`${keyPrefix}-bi-${idx++}`}><em>{match[2]}</em></strong>);
      } else if (match[4] !== undefined) {
        tokens.push(<strong key={`${keyPrefix}-b-${idx++}`}>{match[4]}</strong>);
      } else if (match[6] !== undefined) {
        tokens.push(<em key={`${keyPrefix}-i-${idx++}`}>{match[6]}</em>);
      } else if (match[8] !== undefined) {
        tokens.push(<code key={`${keyPrefix}-c-${idx++}`}>{match[8]}</code>);
      }
      lastIndex = re.lastIndex;
    }
    if (lastIndex < str.length) tokens.push(str.slice(lastIndex));
    return tokens;
  };

  const lines = String(text).split('\n');
  return lines.map((line, i) => (
    <Fragment key={i}>
      {inline(line, i)}
      {i < lines.length - 1 ? <br /> : null}
    </Fragment>
  ));
}

// Live clock component
function LiveClock() {
  const [time, setTime] = useState('');

  useEffect(() => {
    function update() {
      const now = new Date();
      const date = now.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
      const t = now.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      setTime(`${date}  •  ${t}`);
    }
    update();
    const id = setInterval(update, 1000);
    return () => clearInterval(id);
  }, []);

  return (
    <span className="session-clock" aria-label="Current time">{time}</span>
  );
}

// VAD status label inside the ring
function VADStatusLabel({ vadStatus }) {
  if (vadStatus === 'loading') return 'Initialising…';
  if (vadStatus === 'listening') return 'Auto-detecting voice…';
  if (vadStatus === 'speech') return 'Voice detected!';
  if (vadStatus === 'error') return 'VAD error — check mic';
  return 'Starting VAD…';
}

function ChatScreen() {
  const {
    status,
    statusState,
    transcript,
    messages,
    isRecording,
    isTyping,
    isBusy,
    isVADMode,
    vadStatus,
    startRecording,
    stopRecording,
    toggleVADMode,
    startNewSession,
  } = useVoiceAssistant();

  const chatEndRef = useRef(null);

  // Auto-scroll to bottom when new messages arrive
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isTyping]);

  const micDisabled = isBusy && !isRecording;

  // In VAD mode the ring pulses continuously; show 'speech' state brighter
  const isVADSpeech = isVADMode && vadStatus === 'speech';
  const isVADListening = isVADMode && (vadStatus === 'listening' || vadStatus === 'loading');

  return (
    <>
      <div className="bg-orbs" aria-hidden="true">
        <div className="orb orb-1"></div>
        <div className="orb orb-2"></div>
        <div className="orb orb-3"></div>
      </div>

      <div id="app-content" className="app-visible">
        <header className="site-header">
          <div className="header-inner">
            <Link href="/" className="logo">
              <div className="logo-icon" aria-hidden="true">✚</div>
              <span>Your assistant</span>
            </Link>

            <div className={`status-badge ${statusState}`} id="status-badge" aria-live="polite">
              <span className="status-dot"></span>
              <span id="status-text">{status}</span>
            </div>

            <div className="session-bar">
              <LiveClock />
              <button
                className="new-session-btn"
                id="new-session-btn"
                title="Start a new conversation"
                onClick={startNewSession}
              >
                New Session
              </button>
              <button className="new-session-btn" type="button" onClick={signOut}>
                Sign out
              </button>
            </div>
          </div>
        </header>

        <main className="main-content">
          <section className="hero" aria-labelledby="hero-heading">
            <h1 id="hero-heading">Talk to your assistant</h1>
            <p className="hero-sub">Ask what&apos;s on your calendar, who called, or to book, move or cancel something — just speak.</p>
          </section>

          {/* Chat Window */}
          <div className="chat-card" role="log" aria-label="Conversation" aria-live="polite">
            <div className="chat-messages" id="chat-messages">
              {messages.map((msg, i) => (
                <div key={msg.id ?? i} className={`message message-${msg.role}`}>
                  <div className="avatar" aria-hidden="true">{msg.role === 'ai' ? 'AI' : 'You'}</div>
                  <div className="bubble">{renderText(msg.text)}</div>
                </div>
              ))}

              {isTyping && (
                <div className="message message-ai typing" id="typing-indicator">
                  <div className="avatar" aria-hidden="true">AI</div>
                  <div className="bubble">
                    <div className="typing-dots">
                      <span></span><span></span><span></span>
                    </div>
                  </div>
                </div>
              )}

              <div ref={chatEndRef} />
            </div>
          </div>

          {/* Microphone / VAD Controls */}
          <div className="controls">

            {/* VAD mode toggle pill — sits above the mic button */}
            <button
              id="vad-toggle-btn"
              className={`vad-toggle-pill${isVADMode ? ' vad-active' : ''}`}
              onClick={toggleVADMode}
              aria-pressed={isVADMode}
              title={isVADMode ? 'Turn off auto-detection (switch to push-to-talk)' : 'Turn on auto voice detection (hands-free)'}
            >
              <span className={`vad-pill-dot${isVADMode ? ' pulsing' : ''}`} aria-hidden="true"></span>
              {isVADMode ? 'VAD: ON' : 'VAD: OFF'}
            </button>

            {/* Waveform ring — always visible but animated differently per mode */}
            <div
              className={`waveform-ring${isRecording || isVADSpeech ? ' recording' : ''}${isVADListening ? ' vad-listening' : ''}`}
              id="waveform-ring"
              aria-hidden="true"
            >
              <div className="ring r1"></div>
              <div className="ring r2"></div>
              <div className="ring r3"></div>
            </div>

            {/* Push-to-talk button — hidden when VAD is active */}
            {!isVADMode ? (
              <button
                className={`mic-btn${isRecording ? ' is-recording' : ''}`}
                id="mic-btn"
                aria-label="Hold to record your question"
                aria-pressed={isRecording}
                disabled={micDisabled}
                onPointerDown={(e) => { e.preventDefault(); startRecording(); }}
                onPointerUp={stopRecording}
                onPointerLeave={() => { if (isRecording) stopRecording(); }}
                onKeyDown={(e) => {
                  if ((e.key === " " || e.key === "Enter") && !isRecording) {
                    e.preventDefault();
                    startRecording();
                  }
                }}
                onKeyUp={(e) => {
                  if ((e.key === " " || e.key === "Enter") && isRecording) {
                    e.preventDefault();
                    stopRecording();
                  }
                }}
              >
                <svg className="mic-icon" viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4zm7 10a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11h-2z"/>
                </svg>
                <span className="mic-label">
                  {isRecording ? "Recording…" : isBusy ? "Processing…" : "Hold to Speak"}
                </span>
              </button>
            ) : (
              /* VAD active display — shows current VAD state instead of the button */
              <div
                className={`vad-live-indicator${isVADSpeech ? ' vad-speech' : ''}`}
                id="vad-live-indicator"
                role="status"
                aria-live="polite"
                aria-label={`VAD status: ${vadStatus}`}
              >
                <svg className="mic-icon" viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4zm7 10a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11h-2z"/>
                </svg>
                <span className="mic-label">
                  <VADStatusLabel vadStatus={vadStatus} />
                </span>
              </div>
            )}

            <p className="hint" id="hint-text">
              {isVADMode
                ? 'Hands-free mode — speak naturally, the AI will respond automatically.'
                : 'Press and hold the button, then release when done speaking.'}
            </p>
          </div>

          {/* Transcript display */}
          {transcript && (
            <div className="transcript-box" id="transcript-box" aria-live="assertive">
              <span className="transcript-label">You said:</span>
              <span id="transcript-text">{transcript}</span>
            </div>
          )}
        </main>
      </div>
    </>
  );
}

export default function ChatPage() {
  return (
    <RequireSignIn>
      <ChatScreen />
    </RequireSignIn>
  );
}
