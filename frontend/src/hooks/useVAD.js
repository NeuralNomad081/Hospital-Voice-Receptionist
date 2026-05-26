'use client';

import { useRef, useState, useCallback } from 'react';

// ---------------------------------------------------------------------------
// PCM (Float32 16 kHz mono) → WAV Blob encoder
// Silero VAD hands us raw PCM; Whisper on the backend accepts WAV natively.
// ---------------------------------------------------------------------------
function encodeWAV(samples, sampleRate = 16000) {
  const numChannels = 1;
  const bitsPerSample = 16;
  const byteRate = (sampleRate * numChannels * bitsPerSample) / 8;
  const blockAlign = (numChannels * bitsPerSample) / 8;
  const dataSize = samples.length * 2; // Int16 = 2 bytes per sample
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  // RIFF header
  const writeString = (offset, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
  };
  writeString(0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeString(8, 'WAVE');
  writeString(12, 'fmt ');
  view.setUint32(16, 16, true);           // PCM sub-chunk size
  view.setUint16(20, 1, true);            // AudioFormat: PCM
  view.setUint16(22, numChannels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  writeString(36, 'data');
  view.setUint32(40, dataSize, true);

  // PCM data (Float32 → Int16 clamp)
  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

// ---------------------------------------------------------------------------
// useVAD hook
// ---------------------------------------------------------------------------

/**
 * Manages the full lifecycle of the Silero VAD (via @ricky0123/vad-web).
 *
 * @param {object} opts
 * @param {(blob: Blob) => void} opts.onSpeechEnd - Called with a WAV Blob when speech ends.
 * @param {() => void}           opts.onSpeechStart - Called when speech is first detected.
 * @param {() => boolean}        opts.isBusy - Returns true when backend is processing (suppress capture).
 */
export function useVAD({ onSpeechEnd, onSpeechStart, isBusy }) {
  const [vadStatus, setVadStatus] = useState('idle'); // 'idle' | 'loading' | 'listening' | 'speech' | 'error'
  const vadRef = useRef(null);

  // ── Start VAD ────────────────────────────────────────────────────────────
  const startVAD = useCallback(async () => {
    if (vadRef.current) return; // already running

    setVadStatus('loading');

    try {
      // Dynamic import so this module is never loaded during SSR
      const { MicVAD } = await import('@ricky0123/vad-web');

      const myvad = await MicVAD.new({
        // Use Silero v5 model from our self-hosted /public/vad/ assets.
        model:            'v5',
        baseAssetPath:    '/vad/',
        onnxWASMBasePath: '/vad/',
        workletURL:       '/vad/vad.worklet.bundle.min.js',
        ortConfig(ort) {
          ort.env.wasm.numThreads = 1; // Disable multithreading (removes SharedArrayBuffer requirement)
        },

        // Tuning: how long of silence triggers onSpeechEnd (ms)
        positiveSpeechThreshold: 0.6,
        negativeSpeechThreshold: 0.35,
        minSpeechFrames: 4,         // ~256 ms of speech minimum
        redemptionFrames: 8,        // ~512 ms of silence before ending speech

        onSpeechStart: () => {
          // If backend is processing previous turn, ignore this speech burst
          if (isBusy()) return;
          setVadStatus('speech');
          onSpeechStart?.();
        },

        onSpeechEnd: (audio) => {
          // audio is Float32Array PCM at 16 kHz mono
          setVadStatus('listening');
          if (isBusy()) return;
          const blob = encodeWAV(audio);
          onSpeechEnd(blob);
        },

        onVADMisfire: () => {
          // Too short to be real speech — just reset indicator
          setVadStatus('listening');
        },
      });

      await myvad.start();
      vadRef.current = myvad;
      setVadStatus('listening');
    } catch (err) {
      console.error('[useVAD] Failed to initialise Silero VAD:', err);
      setVadStatus('error');
    }
  }, [onSpeechEnd, onSpeechStart, isBusy]);

  // ── Stop VAD ─────────────────────────────────────────────────────────────
  const stopVAD = useCallback(async () => {
    if (!vadRef.current) return;
    try {
      await vadRef.current.destroy();
    } catch (_) {}
    vadRef.current = null;
    setVadStatus('idle');
  }, []);

  return { vadStatus, startVAD, stopVAD };
}
