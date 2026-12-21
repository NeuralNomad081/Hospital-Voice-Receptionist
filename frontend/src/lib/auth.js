'use client';

import { useSyncExternalStore } from 'react';

// The session token from POST /api/auth/login, kept in this browser until it expires
// or you sign out. The backend checks it on every request.
const KEY = 'assistant.session';
const listeners = new Set();

function read() {
  if (typeof window === 'undefined') return null;
  try {
    const s = JSON.parse(window.localStorage.getItem(KEY) || 'null');
    if (!s?.token || Date.parse(s.expires_at) <= Date.now()) return null;
    return s;
  } catch {
    return null;
  }
}

let cached = read();

function emit() {
  cached = read();
  listeners.forEach((fn) => fn());
}

export function getToken() {
  return read()?.token || null;
}

export function signOut() {
  window.localStorage.removeItem(KEY);
  emit();
}

export async function signIn(passcode) {
  const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ passcode }),
  });
  if (!res.ok) {
    const detail = await res.json().then((b) => b.detail).catch(() => null);
    throw new Error(res.status === 429 ? 'Too many tries. Wait a minute.' : detail || 'Sign-in failed.');
  }
  window.localStorage.setItem(KEY, JSON.stringify(await res.json()));
  emit();
}

function subscribe(fn) {
  listeners.add(fn);
  const onStorage = (e) => e.key === KEY && emit(); // sign-in or sign-out in another tab
  window.addEventListener('storage', onStorage);
  return () => {
    listeners.delete(fn);
    window.removeEventListener('storage', onStorage);
  };
}

// undefined while rendering on the server, then true or false in the browser.
export function useSignedIn() {
  return useSyncExternalStore(subscribe, () => !!cached, () => undefined);
}
