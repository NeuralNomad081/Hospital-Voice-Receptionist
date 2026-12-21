'use client';

import { useCallback } from 'react';
import { getToken, signOut } from './auth';

const API_URL = process.env.NEXT_PUBLIC_API_URL;

// JSON fetch against the backend with the session token. Throws an Error whose
// message is the backend's `detail`. A 401 means the session is over: sign out.
export function useApi() {
  return useCallback(async (path, options = {}) => {
    const token = getToken();
    if (!token) {
      signOut();
      throw new Error('Sign in first.');
    }
    const res = await fetch(`${API_URL}${path}`, {
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
        Authorization: `Bearer ${token}`,
      },
    });
    if (res.status === 401) signOut();
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      const detail = Array.isArray(body?.detail) ? body.detail.map((d) => d.msg).join('; ') : body?.detail;
      throw new Error(detail || `Request failed (${res.status})`);
    }
    return res.status === 204 ? null : res.json();
  }, []);
}

export function formatWhen(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleString(undefined, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    hour: 'numeric',
    minute: '2-digit',
  });
}
