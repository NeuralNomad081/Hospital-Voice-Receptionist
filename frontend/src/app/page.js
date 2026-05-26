import Link from 'next/link';
import { SignInButton } from '@clerk/nextjs';
import { auth } from '@clerk/nextjs/server';

export default async function LandingPage() {
  const { userId } = await auth();

  return (
    <>
      <div className="bg-canvas" aria-hidden="true">
        <div className="orb orb-1"></div>
        <div className="orb orb-2"></div>
        <div className="orb orb-3"></div>
        <div className="grid-overlay"></div>
      </div>

      <nav className="nav" id="nav">
        <div className="nav-inner">
          <Link className="nav-logo" href="/">
            <div className="logo-icon" aria-hidden="true">✚</div>
            <span>City General Hospital</span>
          </Link>
          <div className="nav-links">
            <a href="#features">Features</a>
            <a href="#how-it-works">How it works</a>
            
            {userId ? (
              <Link href="/chat" className="nav-cta-btn" id="launch-btn">Launch App →</Link>
            ) : (
              <SignInButton mode="modal">
                <button className="nav-cta-btn" id="launch-btn">Sign In</button>
              </SignInButton>
            )}

          </div>
        </div>
      </nav>

      <main>
        <section className="hero" aria-labelledby="hero-heading">
          <div className="hero-inner">
            <div className="pill-badge animate-in" style={{ '--delay': '0ms' }}>
              <span className="pulse-dot" aria-hidden="true"></span>
              AI-Powered · Voice First · HIPAA-Conscious
            </div>

            <h1 id="hero-heading" className="animate-in" style={{ '--delay': '80ms' }}>
              Your hospital,<br/>
              <span className="gradient-text">always available.</span>
            </h1>

            <p className="hero-sub animate-in" style={{ '--delay': '160ms' }}>
              Ask about departments, check appointment slots, or understand hospital policies — hands-free, in seconds. Our AI receptionist is available 24 / 7.
            </p>

            <div className="hero-cta animate-in" style={{ '--delay': '240ms' }}>
              {userId ? (
                <Link href="/chat" className="btn-primary" id="hero-cta-btn">
                  <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="currentColor">
                    <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4zm7 10a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11h-2z"/>
                  </svg>
                  Talk to the Receptionist
                </Link>
              ) : (
                <SignInButton mode="modal">
                  <button className="btn-primary" id="hero-cta-btn">
                    <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="currentColor">
                      <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4zm7 10a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11h-2z"/>
                    </svg>
                    Sign In to Start
                  </button>
                </SignInButton>
              )}
              <a href="#how-it-works" className="btn-ghost">See how it works</a>
            </div>

            <div className="hero-visual animate-in" style={{ '--delay': '360ms' }} aria-hidden="true">
              <div className="chat-mockup">
                <div className="mockup-header">
                  <div className="mockup-dot red"></div>
                  <div className="mockup-dot yellow"></div>
                  <div className="mockup-dot green"></div>
                  <span>AI Receptionist</span>
                  <div className="mockup-status">
                    <span className="mockup-status-dot"></span> Online
                  </div>
                </div>
                <div className="mockup-body">
                  <div className="mockup-msg ai">
                    <div className="mockup-avatar">AI</div>
                    <div className="mockup-bubble">Hello! I'm the City General AI receptionist. How can I help you today?</div>
                  </div>
                  <div className="mockup-msg user">
                    <div className="mockup-bubble">What are the Cardiology department hours?</div>
                    <div className="mockup-avatar">You</div>
                  </div>
                  <div className="mockup-msg ai">
                    <div className="mockup-avatar">AI</div>
                    <div className="mockup-bubble typing-mock">
                      Cardiology is open <strong>Mon – Fri, 8 AM – 6 PM</strong>. Would you like to book an appointment?
                    </div>
                  </div>
                </div>
                <div className="mockup-footer">
                  <div className="mockup-mic-ring"></div>
                  <div className="mockup-mic">
                    <svg viewBox="0 0 24 24" fill="currentColor">
                      <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4zm7 10a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11h-2z"/>
                    </svg>
                  </div>
                  <span className="mockup-mic-label">Hold to Speak</span>
                </div>
              </div>
            </div>
          </div>
        </section>

        <section className="features" id="features" aria-labelledby="features-heading">
          <div className="section-inner">
            <div className="section-label">Why choose us</div>
            <h2 id="features-heading">Healthcare, intelligently accessible.</h2>
            <p className="section-sub">No hold music. No phone trees. Just a natural conversation with our AI that knows your hospital inside out.</p>
            <div className="features-grid">
               <div className="feature-card">
                <div className="feature-icon">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4z"/>
                    <path d="M19 11a7 7 0 0 1-14 0"/>
                    <line x1="12" y1="18" x2="12" y2="22"/>
                    <line x1="8" y1="22" x2="16" y2="22"/>
                  </svg>
                </div>
                <h3>Voice First</h3>
                <p>Just speak naturally. Powered by Whisper STT and Edge TTS, the AI understands and responds with lifelike audio.</p>
              </div>
            </div>
          </div>
        </section>

        <section className="cta-section" aria-labelledby="cta-heading">
          <div className="cta-inner">
            <h2 id="cta-heading">Ready to experience it?</h2>
            <p>Thousands of patients are already getting instant help. Join them today.</p>
            {userId && (
              <Link href="/chat" className="btn-primary btn-large" id="cta-bottom-btn">
                <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="currentColor">
                  <path d="M12 1a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V5a4 4 0 0 1 4-4zm7 10a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11h-2z"/>
                </svg>
                Talk to the Receptionist
              </Link>
            )}
          </div>
        </section>
      </main>

      <footer className="footer">
        <div className="footer-inner">
          <div className="footer-logo">
            <div className="logo-icon" aria-hidden="true">✚</div>
            <span>City General Hospital</span>
          </div>
          <p className="footer-copy">© 2026 City General Hospital. AI Receptionist powered by Gemini.</p>
        </div>
      </footer>
    </>
  );
}
