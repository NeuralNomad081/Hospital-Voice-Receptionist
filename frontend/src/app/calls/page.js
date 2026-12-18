'use client';

import { useEffect, useState } from 'react';
import { Page } from '@/components/AppNav';
import styles from '@/components/dashboard.module.css';
import { formatWhen, useApi } from '@/lib/api';

const OUTCOME = { booked: 'Booked', pending: 'Needs approval', message: 'Message', no_action: 'No action' };

export default function CallsPage() {
  const api = useApi();
  const [calls, setCalls] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    api('/api/owner/calls?limit=50').then(setCalls).catch((e) => setError(e.message));
  }, [api]);

  return (
    <Page title="Calls" subtitle="Calls your assistant answered, newest first.">
      {error && <p className={styles.error}>{error}</p>}
      {calls === null && !error && <p className={styles.muted}>Loading…</p>}
      {calls?.length === 0 && <p className={styles.muted}>No calls yet.</p>}
      {calls?.map((c) => (
        <div key={c.id} className={styles.card}>
          <div className={`${styles.row} ${styles.spread}`}>
            <strong>{c.from_e164 || 'Withheld number'}</strong>
            <div className={styles.row}>
              <span className={styles.badge}>{OUTCOME[c.outcome] || c.outcome}</span>
              {c.callback_requested && <span className={styles.badge}>Call back</span>}
              <span className={styles.muted}>{formatWhen(c.started_at)}</span>
            </div>
          </div>
          {c.summary && <p style={{ marginTop: '0.5rem' }}>{c.summary}</p>}
          {c.message && <p className={styles.muted} style={{ marginTop: '0.35rem' }}>Message: {c.message}</p>}
        </div>
      ))}
    </Page>
  );
}
