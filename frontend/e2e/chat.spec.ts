import { ask, chats, expect, test, TEST_KEY } from "./fixtures";

const STORAGE_KEY = "racecontrol.chats.v1";

test.beforeEach(async ({ page, api }) => {
  void api; // installs the mocks before the page loads
  await page.goto("/");
  await expect(page.getByLabel("Ask the regulations")).toBeVisible();
});

test("a first question sends no history and starts a saved chat", async ({ page, api }) => {
  await ask(page, "When may a driver rejoin the track?");

  await expect(page.getByText("Test answer for: When may a driver rejoin the track?")).toBeVisible();
  expect(api.asks).toHaveLength(1);
  expect(api.asks[0].history).toBeUndefined();
  expect(api.asks[0].context_embedding).toBeUndefined();
  expect(api.asks[0].query_embedding?.vector).toHaveLength(384);

  const list = chats(page);
  await expect(list.getByText("Saved chats (1)")).toBeVisible();
  await expect(list.getByRole("button", { name: /^When may a driver rejoin the track\?.*1 question/ })).toBeVisible();
  await expect(page.getByLabel("Ask a follow-up")).toBeVisible();
});

test("a follow-up sends the earlier questions and a context vector, never the answers", async ({ page, api }) => {
  await ask(page, "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?");
  await ask(page, "Which rule did he break?");

  expect(api.asks).toHaveLength(2);
  const second = api.asks[1];
  expect(second.history).toEqual(["Why was Yuki Tsunoda penalised at the Qatar Grand Prix?"]);
  expect(second.context_embedding?.vector).toHaveLength(384);
  expect(JSON.stringify(second)).not.toContain("Test answer for");

  // the context vector embeds the previous question and this one, abbreviations spelled out
  const embedded = await page.evaluate(() => (window as unknown as { __embedded: string[] }).__embedded);
  expect(embedded).toContain("Why was Yuki Tsunoda penalised at the Qatar Grand Prix?\nWhich rule did he break?");

  await expect(page.getByText("Question 2 · follow-up")).toBeVisible();
  await expect(chats(page).getByRole("button", { name: /2 questions/ })).toBeVisible();
});

test("only the last four questions are sent as history", async ({ page, api }) => {
  for (const n of [1, 2, 3, 4, 5]) await ask(page, `Question number ${n} about the rules`);
  await ask(page, "And the sixth?");
  expect(api.asks.at(-1)?.history).toEqual([2, 3, 4, 5].map((n) => `Question number ${n} about the rules`));
});

test("chats survive a reload; New chat starts without history; old chats reopen", async ({ page, api }) => {
  await ask(page, "What does the safety car rule say?");
  await ask(page, "And for the virtual one?");

  await page.reload();
  await expect(page.getByRole("heading", { level: 2, name: "And for the virtual one?" })).toHaveCount(0);
  await chats(page).getByRole("button", { name: /^What does the safety car rule say\?/ }).click();
  await expect(page.getByRole("heading", { level: 2, name: "And for the virtual one?" })).toBeVisible();
  await expect(page.getByText("Test answer for: And for the virtual one?")).toBeVisible();

  await chats(page).getByRole("button", { name: "New chat" }).click();
  await expect(page.getByLabel("Ask the regulations")).toBeVisible();
  await ask(page, "How are track limits enforced?");
  expect(api.asks.at(-1)?.history).toBeUndefined();

  await expect(chats(page).getByText("Saved chats (2)")).toBeVisible();
  // the open chat is marked
  await expect(chats(page).getByRole("button", { name: /^How are track limits enforced\?/ })).toHaveAttribute(
    "aria-current",
    "true",
  );
});

test("deleting a chat, and deleting all chats after confirming", async ({ page }) => {
  await ask(page, "First topic question");
  await chats(page).getByRole("button", { name: "New chat" }).click();
  await ask(page, "Second topic question");
  await expect(chats(page).getByText("Saved chats (2)")).toBeVisible();

  // deleting the open chat returns to an empty new chat
  await chats(page).getByRole("button", { name: "Delete chat: Second topic question" }).click();
  await expect(chats(page).getByText("Saved chats (1)")).toBeVisible();
  await expect(page.getByLabel("Ask the regulations")).toBeVisible();

  await chats(page).getByRole("button", { name: "Delete all chats" }).click();
  await chats(page).getByRole("button", { name: "Keep" }).click();
  await expect(chats(page).getByText("Saved chats (1)")).toBeVisible();

  await chats(page).getByRole("button", { name: "Delete all chats" }).click();
  await chats(page).getByRole("button", { name: "Delete all", exact: true }).click();
  await expect(chats(page).getByText("Saved chats (0)")).toBeVisible();
  expect(await page.evaluate((k) => localStorage.getItem(k), STORAGE_KEY)).toBe("[]");
});

test("an API error is shown in the thread and kept with the chat", async ({ page, api }) => {
  api.failNext();
  await ask(page, "Is the API up?");
  await expect(page.getByText("Request failed")).toBeVisible();
  await expect(page.getByText("Test outage.")).toBeVisible();

  await page.reload();
  await chats(page).getByRole("button", { name: /^Is the API up\?/ }).click();
  await expect(page.getByText("Test outage.")).toBeVisible();
});

test("the API key goes with the request but is never written to storage", async ({ page, api }) => {
  await page.getByLabel("Your API key").fill(TEST_KEY);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByText("Connected:")).toBeVisible();

  await ask(page, "Which rule covers unsafe releases?");
  expect(api.asks[0].llm).toEqual({ provider: "groq", model: "test-model", api_key: TEST_KEY });

  const stored = await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }));
  expect(stored).toContain("Which rule covers unsafe releases?");
  expect(stored).not.toContain(TEST_KEY);
});

test("the chat list keeps long titles inside the sidebar", async ({ page }) => {
  const long = "Why was the driver of car number twenty-two penalised after the collision in turn one on lap one";
  await ask(page, long);
  const del = chats(page).getByRole("button", { name: /^Delete chat:/ });
  // on phones the list sits above the thread, which has scrolled to the answer
  await del.scrollIntoViewIfNeeded();
  await expect(del).toBeInViewport();
  const [aside, li] = await Promise.all([
    chats(page).boundingBox(),
    chats(page).locator("li").first().boundingBox(),
  ]);
  expect(li!.x + li!.width).toBeLessThanOrEqual(aside!.x + aside!.width + 1);
});

test("without a model, an example opens its saved answer, labelled, with no API call", async ({ page, api }) => {
  await page.getByRole("button", { name: "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?" }).click();

  await expect(page.getByRole("heading", { level: 2, name: "Which rule did he break?" })).toBeVisible();
  await expect(page.getByText("Saved example answer")).toHaveCount(2);
  await expect(page.getByText("Question 2 · follow-up")).toBeVisible();
  expect(api.asks).toHaveLength(0);

  // a follow-up in that chat is asked live, with the saved questions as history
  await ask(page, "What does that rule say?");
  expect(api.asks).toHaveLength(1);
  expect(api.asks[0].history).toEqual([
    "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?",
    "Which rule did he break?",
  ]);
  await expect(page.getByText("Saved example answer")).toHaveCount(2);
});

test("with a connected model, an example is asked live", async ({ page, api }) => {
  await page.getByLabel("Your API key").fill(TEST_KEY);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByText("Connected:")).toBeVisible();
  await page.getByRole("button", { name: /^Under the 2025 rules/ }).click();
  await expect(page.getByText(/^Test answer for: Under the 2025 rules/)).toBeVisible();
  expect(api.asks).toHaveLength(1);
  await expect(page.getByText("Saved example answer")).toHaveCount(0);
});

test("a slow server shows the waking message until it answers", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  await page.route("**/api/v1/health", async (route) => {
    await gate;
    await route.fulfill({ json: { status: "ok" } });
  });
  await page.reload();
  const banner = page.getByText(/^Starting the server/);
  await expect(banner).toBeVisible({ timeout: 10_000 });
  release();
  await expect(banner).toHaveCount(0);
});

test("a cited decision shows comparable decisions once per chat", async ({ page }) => {
  await page.getByRole("button", { name: "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?" }).click();
  // both saved turns cite the same decision: the table appears under the first only
  const section = page.getByRole("region", { name: "Comparable decisions" });
  await expect(section).toHaveCount(1);
  await expect(section.getByText("Test facts: left the track several times.")).toBeVisible();
  await expect(section.getByText("5 second time penalty.")).toBeVisible();
  await expect(section.getByText("90%")).toBeVisible();
  await expect(section.getByText(/same type · same article ISC AppL\.IV\.2\(c\)/)).toBeVisible();
});
