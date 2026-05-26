'use client';

import { useRef, useState, useCallback } from 'react';

// ---------------------------------------------------------------------------
// PCM (Float32 16 kHz mono) → WAV Blob encoder
// ---------------------------------------------------------------------------
function encodeWAV(samples, sampleRate = 16000) {
  const numChannels = 1;
  const bitsPerSample = 16;
  const byteRate = (sampleRate * numChannels * bitsPerSample) / 8;
  const blockAlign = (numChannels * bitsPerSample) / 8;
  const dataSize = samples.length * 2;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  const writeString = (offset, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
  };
  writeString(0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeString(8, 'WAVE');
  writeString(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, numChannels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  writeString(36, 'data');
  view.setUint32(40, dataSize, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

// ---------------------------------------------------------------------------
// Module-level lazy cache for the MicVAD module + most-recent instance.
// Avoids re-fetching the ~25 MB WASM bundle on every toggle.
// ---------------------------------------------------------------------------
let _vadModulePromise = null;
let _vadInstance = null;        // shared MicVAD instance
let _vadCallbacks = null;       // current owner's callbacks

const _loadVADModule = () => {
  if (!_vadModulePromise) {
    _vadModulePromise = import('@ricky0123/vad-web');
  }
  return _vadModulePromise;
};

const VAD_OPTS = {
  model: 'v5',
  baseAssetPath: '/vad/',
  onnxWASMBasePath: '/vad/',
  workletURL: '/vad/vad.worklet.bundle.min.js',
  ortConfig(ort) { ort.env.wasm.numThreads = 1; },
  positiveSpeechThreshold: 0.6,
  negativeSpeechThreshold: 0.35,
  minSpeechFrames: 4,
  redemptionFrames: 8,
};

/**
 * @param {object} opts
 * @param {(blob: Blob) => void} opts.onSpeechEnd - Called with a WAV Blob when speech ends.
 * @param {() => void}           opts.onSpeechStart - Called when speech is first detected.
 * @param {() => boolean}        opts.isBusy - Returns true when backend is processing.
 */
export function useVAD({ onSpeechEnd, onSpeechStart, isBusy }) {
  const [vadStatus, setVadStatus] = useState('idle');
  const vadRef = useRef(null);

  const startVAD = useCallback(async () => {
    if (vadRef.current) return;
    setVadStatus('loading');

    // Rebind the owning callbacks so a stale (unmounted) consumer can't keep firing.
    _vadCallbacks = {
      onSpeechStart: () => {
        if (isBusy()) return;
        setVadStatus('speech');
        onSpeechStart?.();
      },
      onSpeechEnd: (audio) => {
        setVadStatus('listening');
        if (isBusy()) return;
        const blob = encodeWAV(audio);
        onSpeechEnd(blob);
      },
      onVADMisfire: () => setVadStatus('listening'),
    };

    try {
      if (_vadInstance) {
        // Reuse cached MicVAD instance — module + WASM + ONNX stay warm.
        await _vadInstance.start();
        vadRef.current = _vadInstance;
        setVadStatus('listening');
        return;
      }

      const { MicVAD } = await _loadVADModule();
      _vadInstance = await MicVAD.new({
        ...VAD_OPTS,
        onSpeechStart: () => _vadCallbacks?.onSpeechStart?.(),
        onSpeechEnd: (audio) => _vadCallbacks?.onSpeechEnd?.(audio),
        onVADMisfire: () => _vadCallbacks?.onVADMisfire?.(),
      });

      await _vadInstance.start();
      vadRef.current = _vadInstance;
      setVadStatus('listening');
    } catch (err) {
      console.error('[useVAD] failed to initialise Silero VAD:', err);
      setVadStatus('error');
      _vadInstance = null;
    }
  }, [onSpeechEnd, onSpeechStart, isBusy]);

  const stopVAD = useCallback(async () => {
    if (!vadRef.current) return;
    try {
      // Pause (not destroy): keep the WASM/ONNX warm so the next toggle is instant.
      if (typeof vadRef.current.pause === 'function') {
        vadRef.current.pause();
      } else {
        await vadRef.current.destroy();
        _vadInstance = null;
      }
    } catch (_) {}
    _vadCallbacks = null;
    vadRef.current = null;
    setVadStatus('idle');
  }, []);

  return { vadStatus, startVAD, stopVAD };
}
