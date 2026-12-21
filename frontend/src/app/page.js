'use client';

import Link from 'next/link';
import { useState } from 'react';
import AppNav from '@/components/AppNav';
import styles from '@/components/dashboard.module.css';
import { signIn, useSignedIn } from '@/lib/auth';

const SECTIONS = [
  ['/approvals', 'Approvals', 'Callers not on your list asked for these times.'],
  ['/calls', 'Calls', 'Who called, why, and what was booked.'],
  ['/contacts', 'Contacts', 'The people you know, your notes on them, and who can book you directly.'],
  ['/settings', 'Settings', 'Working hours, your morning briefing, and your Google Calendar.'],
  ['/chat', 'Talk to your assistant', 'Check or change your schedule by voice. You can also text it on Telegram.'],
];

function SignIn() {
  const [passcode, setPasscode] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setError('');
    setBusy(true);
    try {
      await signIn(passcode);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <main className={styles.main} style={{ textAlign: 'center', paddingTop: '20vh', maxWidth: 420 }}>
      <h1 style={{ fontSize: '2rem', marginBottom: '0.75rem' }}>Your personal assistant</h1>
      <p className={styles.muted} style={{ marginBottom: '1.5rem' }}>
        Answers the calls you miss, books people into your calendar, and checks with you first when it should.
      </p>
      <form onSubmit={submit} style={{ display: 'grid', gap: '0.75rem' }}>
        {error && <p className={styles.error}>{error}</p>}
        <input
          className={styles.input}
          type="password"
          autoComplete="current-password"
          placeholder="Passcode"
          aria-label="Passcode"
          value={passcode}
          onChange={(e) => setPasscode(e.target.value)}
          autoFocus
        />
        <button className={styles.button} type="submit" disabled={busy || !passcode}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </main>
  );
}

export default function Home() {
  const signedIn = useSignedIn();
  if (signedIn === undefined) return null;
  if (!signedIn) return <SignIn />;

  return (
    <>
      <AppNav />
      <main className={styles.main}>
        <header className={styles.header}><h1>Your assistant</h1></header>
        {SECTIONS.map(([href, title, text]) => (
          <Link key={href} href={href} style={{ textDecoration: 'none', color: 'inherit' }}>
            <div className={styles.card}>
              <strong>{title}</strong>
              <div className={styles.muted}>{text}</div>
            </div>
          </Link>
        ))}
      </main>
    </>
  );
}
