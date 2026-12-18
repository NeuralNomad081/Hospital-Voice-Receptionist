'use client';

import { useCallback, useEffect, useState } from 'react';
import { Page } from '@/components/AppNav';
import styles from '@/components/dashboard.module.css';
import { formatWhen, useApi } from '@/lib/api';

const RESULT_TEXT = {
  approved: 'Approved — event created.',
  declined: 'Declined.',
  already_decided: 'Already handled.',
  expired: 'This request expired.',
  slot_taken: 'That slot is no longer free.',
  calendar_unavailable: "Couldn't reach your calendar — reconnect it in Settings.",
};

export default function ApprovalsPage() {
  const api = useApi();
  const [items, setItems] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = useCallback(() => {
    api('/api/owner/pending').then(setItems).catch((e) => setError(e.message));
  }, [api]);

  useEffect(load, [load]);

  async function act(id, action) {
    setError('');
    try {
      const { result } = await api(`/api/owner/pending/${id}/${action}`, { method: 'POST' });
      setNotice(RESULT_TEXT[result] || result);
      load();
    } catch (e) {
      setError(e.message);
    }
  }

  return (
    <Page title="Approvals" subtitle="Times that callers not on your approved list asked for.">
      {error && <p className={styles.error}>{error}</p>}
      {notice && <p className={styles.ok}>{notice}</p>}
      {items === null && !error && <p className={styles.muted}>Loading…</p>}
      {items?.length === 0 && <p className={styles.muted}>Nothing waiting for you.</p>}
      {items?.map((p) => (
        <div key={p.id} className={styles.card}>
          <div className={`${styles.row} ${styles.spread}`}>
            <div>
              <strong>{p.caller_name}</strong> · {p.purpose}
              <div className={styles.muted}>
                {formatWhen(p.start_at)} · {p.caller_e164 || 'number withheld'}
                {p.caller_email ? ` · ${p.caller_email}` : ''}
              </div>
            </div>
            <div className={styles.row}>
              <button className={styles.button} onClick={() => act(p.id, 'approve')}>Approve</button>
              <button className={styles.ghost} onClick={() => act(p.id, 'decline')}>Decline</button>
            </div>
          </div>
        </div>
      ))}
    </Page>
  );
}
