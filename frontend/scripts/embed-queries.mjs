// Embeds the labelled retrieval questions exactly as the browser does (same Transformers.js
// package, model, revision, pooling, normalisation and query prefix) so the backend can score
// them: node scripts/embed-queries.mjs <dtype q8|fp32> <eval.jsonl> <out.json>
import { readFileSync, writeFileSync } from "node:fs";
import { pipeline } from "@huggingface/transformers";

const cfg = JSON.parse(readFileSync(new URL("../lib/embedding.json", import.meta.url), "utf8"));
const [dtype = cfg.wasmDtype, setPath, outPath] = process.argv.slice(2);
if (!setPath || !outPath) {
  console.error("usage: node scripts/embed-queries.mjs <dtype> <eval.jsonl> <out.json>");
  process.exit(2);
}
const items = readFileSync(setPath, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
const extractor = await pipeline("feature-extraction", cfg.browserModel, { dtype, revision: cfg.revision });
const out = {};
for (const it of items) {
  const t = await extractor(cfg.queryPrefix + it.query, { pooling: cfg.pooling, normalize: cfg.normalize });
  out[it.id] = Array.from(t.data);
}
writeFileSync(outPath, JSON.stringify(out));
console.log(`embedded ${items.length} queries with ${cfg.browserModel}@${cfg.revision.slice(0, 7)} dtype=${dtype} dims=${out[items[0].id].length}`);
