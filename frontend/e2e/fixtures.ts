// Test doubles for the chat page: a fake embedding worker and a mocked API.
// Nothing here is real data: answers and sources are invented and marked as test output.
import { test as base, expect, type Page } from "@playwright/test";

export const TEST_KEY = "test-key-not-a-real-secret-0001";

/** Replaces window.Worker so the page gets a fixed 384-d vector instead of loading the model. */
function fakeWorker() {
  const w = window as unknown as { __embedded: string[] };
  w.__embedded = [];
  class FakeWorker {
    onmessage: ((ev: { data: unknown }) => void) | null = null;
    onerror: ((ev: unknown) => void) | null = null;
    postMessage(msg: { type: string; id?: number; text?: string }) {
      setTimeout(() => {
        if (msg.type === "init") {
          this.onmessage?.({ data: { type: "ready", device: "wasm", dtype: "q8" } });
        } else if (msg.type === "embed") {
          w.__embedded.push(msg.text ?? "");
          const vector = Array.from({ length: 384 }, (_, i) => (i === 0 ? 1 : 0));
          this.onmessage?.({ data: { type: "vector", id: msg.id, vector } });
        }
      }, 0);
    }
    terminate() {}
    addEventListener() {}
    removeEventListener() {}
  }
  (window as unknown as { Worker: unknown }).Worker = FakeWorker;
}

export type AskBody = {
  question: string;
  history?: string[];
  query_embedding?: { model: string; vector: number[] };
  context_embedding?: { model: string; vector: number[] };
  llm?: { provider: string; model: string; api_key: string };
};

function answer(body: AskBody) {
  const followUp = (body.history?.length ?? 0) > 0;
  return {
    mode: "answer",
    answer: {
      claims: [{ text: `Test answer for: ${body.question}`, citations: ["E1"] }],
      missing_information: "",
    },
    citations: [
      {
        id: "E1",
        document_id: 1,
        url: "https://example.invalid/doc.pdf",
        page: 1,
        pages: [1],
        section: "Test section",
        kind: "article",
        source: "Test regulation, Article 1",
        excerpt: "Test excerpt.",
        span_ids: [1],
        article_id: 1,
        article_path: "1",
        issue: "Issue 1",
        issue_published_at: "2025-01-01",
        effective_date_status: "unverified",
        same_text_issues: [],
        incident_id: null,
        decision_id: null,
        event_name: null,
        is_synthetic: false,
      },
    ],
    coverage: {
      index_version: "test",
      evidence_considered: 1,
      season: null,
      event: null,
      driver: null,
      article_references: [],
      as_of: null,
      synthetic_included: false,
      follow_up: followUp,
    },
    warnings: followUp ? ["Read as a follow-up to your previous question; kept nothing (test)."] : [],
    notice: "Test notice.",
    model: { provider: "user:groq", model: "test-model", attempts: 1 },
    latency_ms: 5,
    trace_id: "test-trace",
  };
}

type Api = { asks: AskBody[]; failNext: () => void };

async function mockApi(page: Page): Promise<Api> {
  const asks: AskBody[] = [];
  let fail = false;
  await page.route("**/api/v1/health", (route) => route.fulfill({ json: { status: "ok" } }));
  await page.route("**/api/v1/incidents/*/similar*", (route) => {
    const id = Number(new URL(route.request().url()).pathname.split("/").at(-2));
    route.fulfill({
      json: {
        incident_id: id,
        method: "test",
        items: [
          {
            id: 9001, season: 2025, event_name: "Test Grand Prix", session: "Race",
            category: "leaving_track_advantage", fact_summary: "Test facts: left the track several times.",
            drivers: ["Test Driver"], outcome: "penalty", is_synthetic: false,
            source: { url: "https://example.invalid/d.pdf", title: "Test", document_no: "1" },
            score: 0.95, fact_similarity: 0.9, same_category: true, same_event: false,
            shared_articles: ["ISC:AppL.IV.2(c)"], penalties: ["5 second time penalty."],
          },
        ],
      },
    });
  });
  await page.route("**/api/v1/llm/providers", (route) =>
    route.fulfill({
      json: {
        byok: "optional",
        providers: [
          { id: "groq", label: "Groq", host: "api.groq.com", default_model: "test-model", data_note: "Test." },
        ],
        notice: "Test.",
      },
    }),
  );
  await page.route("**/api/v1/llm/models", (route) =>
    route.fulfill({ json: { provider: { id: "groq" }, models: [{ id: "test-model", label: "Test model", free: true }] } }),
  );
  await page.route("**/api/v1/ask", async (route) => {
    const body = route.request().postDataJSON() as AskBody;
    asks.push(body);
    if (fail) {
      fail = false;
      return route.fulfill({
        status: 503,
        json: { code: "llm_unavailable", message: "Test outage.", trace_id: "t" },
      });
    }
    return route.fulfill({ json: answer(body) });
  });
  return { asks, failNext: () => (fail = true) };
}

export const test = base.extend<{ api: Api }>({
  api: async ({ page }, use) => {
    await page.addInitScript(fakeWorker);
    const api = await mockApi(page);
    await use(api);
  },
});

export { expect };

/** Types a question in the composer and sends it with Enter; waits for its answer or error. */
export async function ask(page: Page, question: string) {
  const box = page.locator("#q");
  await box.fill(question);
  await box.press("Enter");
  await expect(page.getByRole("heading", { level: 2, name: question })).toBeVisible();
  await expect(page.getByRole("button", { name: "Working" })).toHaveCount(0);
}

export const chats = (page: Page) => page.getByRole("complementary", { name: "Chats" });
