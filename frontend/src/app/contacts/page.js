'use client';

import { useCallback, useEffect, useState } from 'react';
import { Page } from '@/components/AppNav';
import styles from '@/components/dashboard.module.css';
import { useApi } from '@/lib/api';

const EMPTY = { name: '', phone: '', email: '', auto_book: false, notes: '' };

export default function ContactsPage() {
  const api = useApi();
  const [contacts, setContacts] = useState(null);
  const [form, setForm] = useState(EMPTY);
  const [editing, setEditing] = useState(null);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api('/api/owner/contacts').then(setContacts).catch((e) => setError(e.message));
  }, [api]);

  useEffect(load, [load]);

  async function save(e) {
    e.preventDefault();
    setError('');
    try {
      const body = JSON.stringify({ ...form, email: form.email || null, notes: form.notes || null });
      if (editing) await api(`/api/owner/contacts/${editing}`, { method: 'PUT', body });
      else await api('/api/owner/contacts', { method: 'POST', body });
      setForm(EMPTY);
      setEditing(null);
      load();
    } catch (err) {
      setError(err.message);
    }
  }

  async function remove(id) {
    setError('');
    try {
      await api(`/api/owner/contacts/${id}`, { method: 'DELETE' });
      load();
    } catch (err) {
      setError(err.message);
    }
  }

  function edit(c) {
    setEditing(c.id);
    setForm({ name: c.name, phone: c.phone_e164, email: c.email || '', auto_book: c.auto_book, notes: c.notes || '' });
  }

  const set = (k) => (e) => setForm({ ...form, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value });

  return (
    <Page title="Contacts" subtitle="People with auto-book on can be booked straight into your calendar.">
      {error && <p className={styles.error}>{error}</p>}
      <form className={`${styles.card} ${styles.form}`} onSubmit={save}>
        <label>Name<input className={styles.input} value={form.name} onChange={set('name')} required /></label>
        <label>Phone<input className={styles.input} value={form.phone} onChange={set('phone')} placeholder="98765 43210" required /></label>
        <label>Email (for invites)<input className={styles.input} type="email" value={form.email} onChange={set('email')} /></label>
        <label className={styles.row}>
          <input type="checkbox" checked={form.auto_book} onChange={set('auto_book')} /> Auto-book without asking me
        </label>
        <div className={styles.row}>
          <button className={styles.button} type="submit">{editing ? 'Save' : 'Add contact'}</button>
          {editing && <button type="button" className={styles.ghost} onClick={() => { setEditing(null); setForm(EMPTY); }}>Cancel</button>}
        </div>
      </form>
      {contacts === null && !error && <p className={styles.muted}>Loading…</p>}
      {contacts?.length > 0 && (
        <table className={styles.table}>
          <thead><tr><th>Name</th><th>Phone</th><th>Email</th><th>Auto-book</th><th /></tr></thead>
          <tbody>
            {contacts.map((c) => (
              <tr key={c.id}>
                <td>{c.name}</td>
                <td>{c.phone_e164}</td>
                <td>{c.email || '—'}</td>
                <td>{c.auto_book ? 'Yes' : 'No'}</td>
                <td className={styles.row}>
                  <button className={styles.ghost} onClick={() => edit(c)}>Edit</button>
                  <button className={styles.ghost} onClick={() => remove(c.id)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Page>
  );
}
