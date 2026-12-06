/// <reference lib="webworker" />
// Embeds questions in the browser, off the main thread. Tries WebGPU first (fp16 weights) and
// falls back to WebAssembly on the CPU (q8 weights). Model files are fetched once from the
// Hugging Face CDN at a pinned revision and kept in the browser's Cache Storage.
import { env, pipeline, type FeatureExtractionPipeline } from "@huggingface/transformers";
import cfg from "./embedding.json";

export type Device = "webgpu" | "wasm";

export type WorkerIn = { type: "init"; cpuOnly?: boolean } | { type: "embed"; id: number; text: string };

export type WorkerOut =
  | { type: "progress"; file: string; loaded: number; total: number }
  | { type: "ready"; device: Device; dtype: string }
  | { type: "fallback"; reason: string }
  | { type: "init-error"; message: string }
  | { type: "vector"; id: number; vector: number[] }
  | { type: "embed-error"; id: number; message: string };

env.allowLocalModels = false; // only the pinned remote model, never a same-origin path
env.useBrowserCache = true;

// The ONNX runtime comes from this site (public/ort/, copied by scripts/copy-ort.mjs), never from
// a CDN. Same file choice as Transformers.js: the asyncify build, except Safari before 26
// without WebGPU. No blob-URL wasm cache, so the CSP needs no blob: script source.
function ortSuffix(): string {
  const ua = navigator.userAgent;
  const m = /Version\/(\d+)[^ ]* .*Safari\//.exec(ua);
  const oldSafari = m !== null && !/Chrome|Chromium|Edg|CriOS|FxiOS/.test(ua) && Number(m[1]) < 26;
  return oldSafari && !("gpu" in navigator) ? "" : ".asyncify";
}
const ortBase = new URL("/ort/", self.location.origin).href;
env.useWasmCache = false;
if (env.backends.onnx.wasm) {
  env.backends.onnx.wasm.wasmPaths = {
    mjs: `${ortBase}ort-wasm-simd-threaded${ortSuffix()}.mjs`,
    wasm: `${ortBase}ort-wasm-simd-threaded${ortSuffix()}.wasm`,
  };
}

const post = (m: WorkerOut) => (self as unknown as DedicatedWorkerGlobalScope).postMessage(m);

let extractor: FeatureExtractionPipeline | null = null;
let loading: Promise<void> | null = null;

function onProgress(p: unknown) {
  const e = p as { status?: string; file?: string; loaded?: number; total?: number };
  if (e.status === "progress" && e.file && typeof e.loaded === "number" && typeof e.total === "number") {
    post({ type: "progress", file: e.file, loaded: e.loaded, total: e.total });
  }
}

async function hasWebGPU(): Promise<boolean> {
  const gpu = (navigator as Navigator & { gpu?: { requestAdapter(): Promise<unknown> } }).gpu;
  if (!gpu) return false;
  try {
    return (await gpu.requestAdapter()) != null;
  } catch {
    return false;
  }
}

async function load(device: Device): Promise<FeatureExtractionPipeline> {
  const dtype = device === "webgpu" ? cfg.webgpuDtype : cfg.wasmDtype;
  const p = await pipeline("feature-extraction", cfg.browserModel, {
    device,
    dtype: dtype as "fp16" | "q8",
    revision: cfg.revision,
    progress_callback: onProgress,
  });
  // A one-word warm-up proves the backend can actually run the model.
  await p("warm up", { pooling: cfg.pooling as "cls", normalize: cfg.normalize });
  return p;
}

async function init(cpuOnly: boolean) {
  if (!cpuOnly && (await hasWebGPU())) {
    try {
      extractor = await load("webgpu");
      post({ type: "ready", device: "webgpu", dtype: cfg.webgpuDtype });
      return;
    } catch (e) {
      post({ type: "fallback", reason: e instanceof Error ? e.message : String(e) });
    }
  }
  extractor = await load("wasm");
  post({ type: "ready", device: "wasm", dtype: cfg.wasmDtype });
}

self.onmessage = async (ev: MessageEvent<WorkerIn>) => {
  const msg = ev.data;
  if (msg.type === "init") {
    loading ??= init(msg.cpuOnly === true).catch((e) => {
      loading = null; // allow a retry
      post({ type: "init-error", message: e instanceof Error ? e.message : String(e) });
    });
    return;
  }
  if (msg.type === "embed") {
    try {
      if (loading) await loading;
      if (!extractor) throw new Error("the search model is not loaded");
      const out = await extractor(cfg.queryPrefix + msg.text, {
        pooling: cfg.pooling as "cls",
        normalize: cfg.normalize,
      });
      post({ type: "vector", id: msg.id, vector: Array.from(out.data as Float32Array) });
    } catch (e) {
      post({ type: "embed-error", id: msg.id, message: e instanceof Error ? e.message : String(e) });
    }
  }
};
