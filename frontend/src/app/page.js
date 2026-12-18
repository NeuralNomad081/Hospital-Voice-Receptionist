import Link from 'next/link';
import { SignInButton } from '@clerk/nextjs';
import { auth } from '@clerk/nextjs/server';
import AppNav from '@/components/AppNav';
import styles from '@/components/dashboard.module.css';

const SECTIONS = [
  ['/approvals', 'Approvals', 'Callers not on your list asked for these times.'],
  ['/calls', 'Calls', 'Who called, why, and what was booked.'],
  ['/contacts', 'Contacts', 'People who can be booked without asking you.'],
  ['/settings', 'Settings', 'Working hours, buffers, and your Google Calendar.'],
  ['/chat', 'Talk to your assistant', 'Check or change your schedule by voice.'],
];

export default async function Home() {
  const { userId } = await auth();

  if (!userId) {
    return (
      <main className={styles.main} style={{ textAlign: 'center', paddingTop: '20vh' }}>
        <h1 style={{ fontSize: '2rem', marginBottom: '0.75rem' }}>Your personal assistant</h1>
        <p className={styles.muted} style={{ marginBottom: '1.5rem' }}>
          Answers the calls you miss, books people into your calendar, and checks with you first when it should.
        </p>
        <SignInButton mode="modal">
          <button className={styles.button}>Sign in</button>
        </SignInButton>
      </main>
    );
  }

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
