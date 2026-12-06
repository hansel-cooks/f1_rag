"use client";

// Owns the embedding Web Worker and exposes its state to React.
import { useCallback, useEffect, useRef, useState } from "react";
import cfg from "./embedding.json";
import type { Device, WorkerIn, WorkerOut } from "./embed.worker";

export type EmbedStatus =
  | { kind: "idle" }
  | { kind: "loading"; loaded: number; total: number; note?: string }
  | { kind: "ready"; device: Device; dtype: string; note?: string }
  | { kind: "error"; message: string };

export interface QueryEmbedding {
  model: string;
  vector: number[];
}

type Pending = { resolve: (v: number[]) => void; reject: (e: Error) => void };

export function useEmbedder() {
  const worker = useRef<Worker | null>(null);
  const pending = useRef(new Map<number, Pending>());
  const files = useRef(new Map<string, { loaded: number; total: number }>());
  const nextId = useRef(1);
  const [status, setStatus] = useState<EmbedStatus>({ kind: "idle" });

  const start = useCallback(() => {
    if (!worker.current) {
      const w = new Worker(new URL("./embed.worker.ts", import.meta.url), { type: "module" });
      w.onmessage = (ev: MessageEvent<WorkerOut>) => {
        const m = ev.data;
        if (m.type === "progress") {
          files.current.set(m.file, { loaded: m.loaded, total: m.total });
          let loaded = 0;
          let total = 0;
          for (const f of files.current.values()) {
            loaded += f.loaded;
            total += f.total;
          }
          setStatus((s) => ({ kind: "loading", loaded, total, note: s.kind === "loading" ? s.note : undefined }));
        } else if (m.type === "fallback") {
          files.current.clear();
          setStatus({ kind: "loading", loaded: 0, total: 0, note: "WebGPU unavailable, using the CPU" });
        } else if (m.type === "ready") {
          setStatus({ kind: "ready", device: m.device, dtype: m.dtype });
        } else if (m.type === "init-error") {
          setStatus({ kind: "error", message: m.message });
          for (const p of pending.current.values()) p.reject(new Error(m.message));
          pending.current.clear();
        } else if (m.type === "vector" || m.type === "embed-error") {
          const p = pending.current.get(m.id);
          pending.current.delete(m.id);
          if (p && m.type === "vector") p.resolve(m.vector);
          else if (p && m.type === "embed-error") p.reject(new Error(m.message));
        }
      };
      w.onerror = (e) => setStatus({ kind: "error", message: e.message || "the search model worker failed" });
      worker.current = w;
    }
    setStatus((s) => (s.kind === "ready" ? s : { kind: "loading", loaded: 0, total: 0 }));
    // ?cpu=1 skips WebGPU, for testing the fallback or working around a misbehaving GPU driver.
    const cpuOnly = new URLSearchParams(window.location.search).get("cpu") === "1";
    worker.current.postMessage({ type: "init", cpuOnly } satisfies WorkerIn);
  }, []);

  useEffect(() => {
    start();
    return () => {
      worker.current?.terminate();
      worker.current = null;
    };
  }, [start]);

  const embed = useCallback(
    (text: string): Promise<QueryEmbedding> =>
      new Promise((resolve, reject) => {
        const w = worker.current;
        if (!w) return reject(new Error("the search model is not running"));
        const id = nextId.current++;
        pending.current.set(id, {
          resolve: (vector) => resolve({ model: cfg.indexModel, vector }),
          reject,
        });
        w.postMessage({ type: "embed", id, text } satisfies WorkerIn);
      }),
    [],
  );

  return { status, embed, retry: start };
}
