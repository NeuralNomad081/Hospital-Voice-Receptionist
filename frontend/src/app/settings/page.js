'use client';

import { useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import { Page } from '@/components/AppNav';
import styles from '@/components/dashboard.module.css';
import { useApi } from '@/lib/api';

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function SettingsForm() {
  const api = useApi();
  const params = useSearchParams();
  const [s, setS] = useState(null);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    api('/api/owner/settings').then(setS).catch((e) => setError(e.message));
  }, [api]);

  async function connectGoogle() {
    try {
      const { url } = await api('/api/google/connect');
      window.location.href = url;
    } catch (e) {
      setError(e.message);
    }
  }

  async function save(e) {
    e.preventDefault();
    setError('');
    setSaved(false);
    try {
      const { google_connected, timezone, ...body } = s;
      setS({ ...(await api('/api/owner/settings', { method: 'PUT', body: JSON.stringify(body) })) });
      setSaved(true);
    } catch (err) {
      setError(err.message);
    }
  }

  const toggleDay = (d) =>
    setS({ ...s, work_days: s.work_days.includes(d) ? s.work_days.filter((x) => x !== d) : [...s.work_days, d] });
  const setNum = (k) => (e) => setS({ ...s, [k]: Number(e.target.value) });
  const setStr = (k) => (e) => setS({ ...s, [k]: e.target.value });

  if (!s) return error ? <p className={styles.error}>{error}</p> : <p className={styles.muted}>Loading…</p>;

  return (
    <>
      {error && <p className={styles.error}>{error}</p>}
      {params.get('google') === 'connected' && <p className={styles.ok}>Google Calendar connected.</p>}
      <div className={`${styles.card} ${styles.row} ${styles.spread}`}>
        <div>
          <strong>Google Calendar</strong>
          <div className={styles.muted}>{s.google_connected ? 'Connected' : 'Not connected — the assistant can’t book until you connect.'}</div>
        </div>
        <button className={s.google_connected ? styles.ghost : styles.button} onClick={connectGoogle}>
          {s.google_connected ? 'Reconnect' : 'Connect Google'}
        </button>
      </div>
      <form className={`${styles.card} ${styles.form}`} onSubmit={save}>
        <label>Working days
          <div className={styles.days}>
            {DAYS.map((name, i) => (
              <button type="button" key={name} className={s.work_days.includes(i) ? styles.dayOn : styles.day} onClick={() => toggleDay(i)}>
                {name}
              </button>
            ))}
          </div>
        </label>
        <div className={styles.row}>
          <label>Start<input className={styles.input} type="time" value={s.work_start} onChange={setStr('work_start')} /></label>
          <label>End<input className={styles.input} type="time" value={s.work_end} onChange={setStr('work_end')} /></label>
        </div>
        <label>Default meeting length (minutes)<input className={styles.input} type="number" min="15" max="240" value={s.default_duration_min} onChange={setNum('default_duration_min')} /></label>
        <label>Buffer between meetings (minutes)<input className={styles.input} type="number" min="0" max="60" value={s.buffer_min} onChange={setNum('buffer_min')} /></label>
        <label>Max meetings per day<input className={styles.input} type="number" min="1" max="20" value={s.max_per_day} onChange={setNum('max_per_day')} /></label>
        <label>Daily briefing on Telegram
          <div className={styles.row}>
            <input className={styles.input} type="time" value={s.briefing_time} disabled={!s.briefing_time} onChange={setStr('briefing_time')} />
            <label className={styles.row}>
              <input type="checkbox" checked={!!s.briefing_time} onChange={(e) => setS({ ...s, briefing_time: e.target.checked ? '08:00' : '' })} />
              On
            </label>
          </div>
        </label>
        <p className={styles.muted}>Times use your timezone, {s.timezone}. Change it with OWNER_TIMEZONE on the server.</p>
        <div className={styles.row}>
          <button className={styles.button} type="submit">Save</button>
          {saved && <span className={styles.muted}>Saved.</span>}
        </div>
      </form>
    </>
  );
}

export default function SettingsPage() {
  return (
    <Page title="Settings" subtitle="When the assistant may book you, which calendar it uses, and your morning briefing.">
      <Suspense fallback={<p className={styles.muted}>Loading…</p>}>
        <SettingsForm />
      </Suspense>
    </Page>
  );
}
