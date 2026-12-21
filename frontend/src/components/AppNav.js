'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import RequireSignIn from './RequireSignIn';
import { signOut } from '@/lib/auth';
import styles from './dashboard.module.css';

const LINKS = [
  ['/approvals', 'Approvals'],
  ['/calls', 'Calls'],
  ['/contacts', 'Contacts'],
  ['/settings', 'Settings'],
  ['/chat', 'Talk'],
];

export default function AppNav() {
  const path = usePathname();
  return (
    <nav className={styles.nav}>
      <Link href="/" className={styles.brand}>Assistant</Link>
      <div className={styles.links}>
        {LINKS.map(([href, label]) => (
          <Link key={href} href={href} className={path === href ? styles.active : undefined}>
            {label}
          </Link>
        ))}
        <button type="button" className={styles.ghost} onClick={signOut}>Sign out</button>
      </div>
    </nav>
  );
}

export function Page({ title, subtitle, children }) {
  return (
    <RequireSignIn>
      <AppNav />
      <main className={styles.main}>
        <header className={styles.header}>
          <h1>{title}</h1>
          {subtitle && <p>{subtitle}</p>}
        </header>
        {children}
      </main>
    </RequireSignIn>
  );
}
