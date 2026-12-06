// Copies the ONNX Runtime Web files the embedding worker needs into public/ort/, so they are
// served from this site instead of a third-party CDN (Transformers.js defaults to jsDelivr).
// Runs before `next dev` and `next build`; public/ort/ is git-ignored.
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
// The package's "exports" hide package.json, so read it from node_modules directly. This is the
// copy Transformers.js imports (npm installs a single copy).
const pkgDir = join(root, "node_modules", "onnxruntime-web");
const { version } = JSON.parse(readFileSync(join(pkgDir, "package.json"), "utf8"));
const src = join(pkgDir, "dist");
const out = join(root, "public", "ort");

// asyncify: the default build (WebGPU + CPU); plain: Safari before 26 without WebGPU.
const files = [
  "ort-wasm-simd-threaded.asyncify.mjs",
  "ort-wasm-simd-threaded.asyncify.wasm",
  "ort-wasm-simd-threaded.mjs",
  "ort-wasm-simd-threaded.wasm",
];
mkdirSync(out, { recursive: true });
for (const f of files) copyFileSync(join(src, f), join(out, f));
writeFileSync(join(out, "VERSION"), `${version}\n`);
console.log(`copied onnxruntime-web ${version} runtime (${files.length} files) to public/ort/`);
