// Captures docs/img/screenshot.png for the README from the running app (default
// http://localhost:3000 with its API): opens the saved Tsunoda example and photographs the
// first answer down to the comparable decisions. Uses the installed Google Chrome.
//   node scripts/readme-screenshot.mjs [baseUrl]
import { chromium } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const base = process.argv[2] ?? "http://localhost:3000";
const out = resolve(dirname(fileURLToPath(import.meta.url)), "../../docs/img/screenshot.png");
mkdirSync(dirname(out), { recursive: true });

const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ viewport: { width: 1280, height: 1500 }, deviceScaleFactor: 1 });
await page.goto(base);
await page.addStyleTag({ content: "nextjs-portal { display: none !important; }" }); // dev-mode badge
await page.getByRole("button", { name: "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?" }).click();
const table = page.getByRole("region", { name: "Comparable decisions" }).locator("table");
await table.waitFor({ timeout: 60_000 });
await page.evaluate(() => window.scrollTo(0, 0));
const bottom = await table.evaluate((t) => t.getBoundingClientRect().bottom + window.scrollY);
await page.screenshot({ path: out, clip: { x: 0, y: 0, width: 1280, height: Math.ceil(bottom + 24) }, fullPage: true });
await browser.close();
console.log(`wrote ${out}`);
