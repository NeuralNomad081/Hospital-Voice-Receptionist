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

function emit() {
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
  scheduleExpiry();
}

// Wake subscribers when the stored session expires, so signed-in UI goes away on time.
let expiryTimer = null;
function scheduleExpiry() {
  clearTimeout(expiryTimer);
  const s = read();
  if (!s) return;
  // setTimeout can't wait more than ~24.8 days; re-check then if the session lasts longer.
  const wait = Math.min(Date.parse(s.expires_at) - Date.now() + 1000, 2 ** 31 - 1);
  expiryTimer = setTimeout(() => {
    emit();
    scheduleExpiry();
  }, wait);
}

// Sign-in or sign-out in another tab: re-arm the expiry timer for the new session too.
// One listener for the whole page, added with the first subscriber.
function onStorage(e) {
  if (e.key !== KEY) return;
  scheduleExpiry();
  emit();
}

function subscribe(fn) {
  listeners.add(fn);
  if (listeners.size === 1) {
    window.addEventListener('storage', onStorage);
    scheduleExpiry();
  }
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0) {
      window.removeEventListener('storage', onStorage);
      clearTimeout(expiryTimer);
    }
  };
}

// undefined while rendering on the server, then true or false in the browser.
// The snapshot reads storage each time, so an expired session reads as signed out.
export function useSignedIn() {
  return useSyncExternalStore(subscribe, () => !!read(), () => undefined);
}
