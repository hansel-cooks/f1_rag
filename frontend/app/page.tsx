"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, ask, type Citation } from "@/lib/api";
import { useEmbedder, type EmbedStatus } from "@/lib/useEmbedder";
import { expandAbbreviations } from "@/lib/acronyms";
import { useLlmConnection } from "@/lib/useLlmConnection";
import { historyOf, newId, useChats, type Chat, type Turn } from "@/lib/chats";
import { ModelPanel } from "./ModelPanel";
import { CitationDrawer, ErrorBox, Loading, Result } from "./Answer";

const EXAMPLES = [
  "Under the 2025 rules, when may a driver rejoin the track after leaving it?",
  "What does the driving standards guidance say about more than one change of direction?",
  "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?",
];

type Pending = { chatId: string; turnId: string; started: number };

export default function AskPage() {
  const [question, setQuestion] = useState("");
  const [season, setSeason] = useState("");
  const [asOf, setAsOf] = useState("");
  const [activeId, setActiveId] = useState<string>(() => newId());
  const [pending, setPending] = useState<Pending | null>(null);
  const [open, setOpen] = useState<Citation | null>(null);
  const abort = useRef<AbortController | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const embedder = useEmbedder();
  const llm = useLlmConnection();
  const store = useChats();

  const chat = store.chats.find((c) => c.id === activeId);
  const turns = chat?.turns ?? [];
  const busy = pending !== null;
  const tooShort = question.trim().length < 3;

  function newChat() {
    setActiveId(newId());
    setQuestion("");
    input.current?.focus();
  }

  async function submit(q = question) {
    q = q.trim();
    if (q.length < 3 || busy) return;
    const chatId = activeId;
    const history = historyOf(chat);
    const turn: Turn = { id: newId(), question: q, askedAt: Date.now() };
    store.addTurn(chatId, turn);
    setPending({ chatId, turnId: turn.id, started: Date.now() });
    setQuestion("");
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    try {
      let queryEmbedding, contextEmbedding;
      try {
        queryEmbedding = await embedder.embed(expandAbbreviations(q));
        // the server uses this vector if it reads the question as a follow-up
        if (history.length) contextEmbedding = await embedder.embed(expandAbbreviations(`${history.at(-1)}\n${q}`));
      } catch (e) {
        throw new ApiError("embedding_error", `The search model in your browser failed: ${String(e)}`, 0, null, null);
      }
      if (ctl.signal.aborted) throw new DOMException("Aborted", "AbortError");
      const data = await ask(
        {
          question: q,
          season: season ? Number(season) : undefined,
          asOf: asOf || undefined,
          queryEmbedding,
          history,
          contextEmbedding,
          llm: llm.credential(),
        },
        ctl.signal,
      );
      store.finishTurn(chatId, turn.id, { response: data });
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") {
        store.removeTurn(chatId, turn.id); // cancelled: give the question back
        setQuestion(q);
      } else {
        const err = e instanceof ApiError ? e : new ApiError("client_error", String(e), 0, null, null);
        store.finishTurn(chatId, turn.id, { error: { code: err.code, message: err.message } });
      }
    } finally {
      setPending(null);
      input.current?.focus();
    }
  }

  // keep the newest turn in view
  const end = useRef<HTMLDivElement>(null);
  const lastTurnId = turns.at(-1)?.id;
  useEffect(() => {
    if (lastTurnId) end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [lastTurnId, pending]);

  return (
    <>
      <header className="bg-navy text-white">
        <div className="mx-auto flex max-w-6xl items-end justify-between gap-4 px-5 pt-5 pb-4">
          <div>
            <p className="font-display text-3xl font-bold uppercase tracking-wide leading-none">
              RaceControl <span className="text-red">AI</span>
            </p>
            <p className="mt-1 text-sm text-grey-300">
              Independent analysis of F1 sporting regulations and stewards&apos; decisions. Not an official
              steward and not affiliated with the FIA or Formula 1.
            </p>
          </div>
        </div>
        <div className="h-1 bg-red" aria-hidden="true" />
      </header>

      <div className="mx-auto max-w-6xl px-5 py-6 lg:grid lg:grid-cols-[15rem_minmax(0,1fr)] lg:gap-8">
        <ChatList
          chats={store.chats}
          activeId={activeId}
          pendingChatId={pending?.chatId ?? null}
          onNew={newChat}
          onOpen={(id) => {
            setActiveId(id);
            input.current?.focus();
          }}
          onDelete={(id) => {
            store.deleteChat(id);
            if (id === activeId) newChat();
          }}
          onDeleteAll={() => {
            store.deleteAll();
            newChat();
          }}
        />

        <main className="min-w-0">
          <div className="mb-6">
            <ModelPanel llm={llm} />
          </div>

          <section aria-label="Conversation" aria-live="polite" aria-busy={busy} className="grid gap-8">
            {turns.length === 0 && !busy && <Idle onPick={(q) => void submit(q)} />}
            {turns.map((t, i) => (
              <TurnView
                key={t.id}
                turn={t}
                index={i}
                pending={pending?.turnId === t.id ? pending : null}
                modelReady={embedder.status.kind === "ready"}
                onOpen={setOpen}
              />
            ))}
            <div ref={end} />
          </section>

          <form
            className="mt-8 grid gap-3 border-t border-grey-300 pt-5"
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
          >
            <div className="flex items-center justify-between gap-3">
              <label htmlFor="q" className="font-display text-xl font-semibold uppercase tracking-wide">
                {turns.length ? "Ask a follow-up" : "Ask the regulations"}
              </label>
              {turns.length > 0 && (
                <button
                  type="button"
                  onClick={newChat}
                  className="rounded border border-grey-500 px-3 py-1 text-sm font-semibold text-grey-700 hover:bg-grey-100"
                >
                  New chat
                </button>
              )}
            </div>
            <textarea
              id="q"
              ref={input}
              rows={3}
              maxLength={1000}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void submit();
                }
              }}
              placeholder={
                turns.length
                  ? "For example: why was he penalised? Which rule applies?"
                  : "For example: when may a driver rejoin the track after leaving it?"
              }
              aria-describedby="q-help"
              className="w-full resize-y rounded border border-grey-300 bg-white px-3 py-2 text-base shadow-sm placeholder:text-grey-500 focus:border-navy"
            />
            <div className="flex flex-wrap items-end gap-4">
              <div className="grid gap-1">
                <label htmlFor="season" className="text-sm font-semibold text-grey-700">
                  Season
                </label>
                <select
                  id="season"
                  value={season}
                  onChange={(e) => setSeason(e.target.value)}
                  className="rounded border border-grey-300 bg-white px-2 py-1.5"
                >
                  <option value="">From the question</option>
                  <option value="2025">2025</option>
                </select>
              </div>
              <div className="grid gap-1">
                <label htmlFor="asof" className="text-sm font-semibold text-grey-700">
                  Published on or before
                </label>
                <input
                  id="asof"
                  type="date"
                  value={asOf}
                  onChange={(e) => setAsOf(e.target.value)}
                  className="rounded border border-grey-300 bg-white px-2 py-1"
                />
              </div>
              <div className="ml-auto flex gap-2">
                {busy && (
                  <button
                    type="button"
                    onClick={() => abort.current?.abort()}
                    className="rounded border border-grey-500 px-4 py-2 font-semibold text-grey-700 hover:bg-grey-100"
                  >
                    Cancel
                  </button>
                )}
                <button
                  type="submit"
                  disabled={tooShort || busy}
                  className="rounded bg-red px-5 py-2 font-display text-lg font-semibold uppercase tracking-wide text-white hover:bg-red-dark disabled:cursor-not-allowed disabled:bg-grey-300 disabled:text-grey-700"
                >
                  {busy ? "Working" : "Ask"}
                </button>
              </div>
            </div>
            <p id="q-help" className="text-sm text-grey-700">
              {llm.conn.kind === "connected"
                ? `Your question, your earlier questions in this chat and the matching passages are sent to ${llm.conn.provider.label} with your key. `
                : llm.catalog?.byok === "required"
                  ? "No language model is connected: you will get the matching sources without a written answer. "
                  : "Questions are sent to this server's configured language model (Google Gemini free tier may use them to improve its products). "}
              Do not enter personal or confidential information. Enter sends, Shift+Enter adds a line.
            </p>
            <EmbedStatusLine status={embedder.status} onRetry={embedder.retry} />
          </form>
        </main>
      </div>

      <CitationDrawer citation={open} onClose={() => setOpen(null)} />
    </>
  );
}

function TurnView({
  turn,
  index,
  pending,
  modelReady,
  onOpen,
}: {
  turn: Turn;
  index: number;
  pending: Pending | null;
  modelReady: boolean;
  onOpen: (c: Citation) => void;
}) {
  const followUp = turn.response?.coverage.follow_up;
  return (
    <article aria-labelledby={`q-${turn.id}`} className="grid gap-4">
      <div>
        <p className="font-mono text-xs uppercase tracking-wide text-grey-500">
          Question {index + 1}
          {followUp ? " · follow-up" : ""}
        </p>
        <h2 id={`q-${turn.id}`} className="font-display text-2xl font-semibold leading-tight">
          {turn.question}
        </h2>
      </div>
      {pending ? (
        <Loading started={pending.started} modelReady={modelReady} />
      ) : turn.response ? (
        <Result data={turn.response} onOpen={onOpen} />
      ) : turn.error ? (
        <ErrorBox error={new ApiError(turn.error.code, turn.error.message, 0, null, null)} />
      ) : (
        <p className="text-sm text-grey-700">No answer was received (the page was closed before it arrived).</p>
      )}
    </article>
  );
}

function ChatList({
  chats,
  activeId,
  pendingChatId,
  onNew,
  onOpen,
  onDelete,
  onDeleteAll,
}: {
  chats: Chat[];
  activeId: string;
  pendingChatId: string | null;
  onNew: () => void;
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
  onDeleteAll: () => void;
}) {
  const [confirmAll, setConfirmAll] = useState(false);
  const fmt = useMemo(() => new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short" }), []);
  return (
    <aside aria-label="Chats" className="mb-6 lg:mb-0">
      <button
        type="button"
        onClick={onNew}
        className="w-full rounded bg-navy px-4 py-2 font-display text-lg font-semibold uppercase tracking-wide text-white hover:bg-navy-2"
      >
        New chat
      </button>
      <details className="mt-4" open>
        <summary className="cursor-pointer font-display text-base font-semibold uppercase tracking-wide text-grey-700">
          Saved chats ({chats.length})
        </summary>
        {chats.length === 0 ? (
          <p className="mt-2 text-sm text-grey-700">Your chats will appear here.</p>
        ) : (
          <ul className="mt-2 grid grid-cols-[minmax(0,1fr)] gap-px overflow-hidden rounded border border-grey-300 bg-grey-300">
            {chats.map((c) => (
              <li key={c.id} className={`flex items-stretch ${c.id === activeId ? "bg-grey-100" : "bg-white"}`}>
                <button
                  type="button"
                  onClick={() => onOpen(c.id)}
                  aria-current={c.id === activeId ? "true" : undefined}
                  className="min-w-0 flex-1 px-3 py-2 text-left hover:bg-grey-50"
                >
                  <span className="block truncate text-sm font-semibold">{c.title}</span>
                  <span className="block font-mono text-xs text-grey-500">
                    {fmt.format(c.updated)} · {c.turns.length} {c.turns.length === 1 ? "question" : "questions"}
                    {c.id === pendingChatId ? " · working" : ""}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onDelete(c.id)}
                  aria-label={`Delete chat: ${c.title}`}
                  className="px-2 text-grey-500 hover:bg-grey-50 hover:text-red"
                >
                  <span aria-hidden="true">×</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-3 text-xs text-grey-700">
          Chats are saved in this browser only, never on the server. Your API key is never saved.
        </p>
        {chats.length > 0 &&
          (confirmAll ? (
            <p className="mt-2 flex flex-wrap items-center gap-2 text-xs">
              <span>Delete all {chats.length} chats?</span>
              <button
                type="button"
                onClick={() => {
                  onDeleteAll();
                  setConfirmAll(false);
                }}
                className="rounded bg-red px-2 py-0.5 font-semibold text-white hover:bg-red-dark"
              >
                Delete all
              </button>
              <button type="button" onClick={() => setConfirmAll(false)} className="underline underline-offset-2">
                Keep
              </button>
            </p>
          ) : (
            <button
              type="button"
              onClick={() => setConfirmAll(true)}
              className="mt-2 text-xs text-grey-700 underline underline-offset-2 hover:text-red"
            >
              Delete all chats
            </button>
          ))}
      </details>
    </aside>
  );
}

function Idle({ onPick }: { onPick: (q: string) => void }) {
  return (
    <div>
      <h2 className="font-display text-lg font-semibold uppercase tracking-wide text-grey-700">Try</h2>
      <ul className="mt-2 grid gap-1">
        {EXAMPLES.map((q) => (
          <li key={q}>
            <button
              type="button"
              onClick={() => onPick(q)}
              className="text-left text-navy underline decoration-grey-300 underline-offset-4 hover:decoration-red"
            >
              {q}
            </button>
          </li>
        ))}
      </ul>
      <p className="mt-5 text-sm text-grey-700">
        Answers use the 2025 F1 Sporting Regulations, Appendix L Chapter IV and 2025 stewards&apos; decisions.
        Every statement must cite a source that the server has checked; if it cannot, you get the sources
        without an answer. Ask follow-ups in the same chat (&quot;why was he penalised?&quot;); start a new chat for a
        new topic.
      </p>
    </div>
  );
}

function mb(bytes: number): string {
  return (bytes / 1e6).toFixed(bytes < 1e7 ? 1 : 0);
}

function EmbedStatusLine({ status, onRetry }: { status: EmbedStatus; onRetry: () => void }) {
  let text: React.ReactNode;
  if (status.kind === "ready") {
    text = <>Search model ready in your browser ({status.device === "webgpu" ? "WebGPU" : "CPU, WebAssembly"}).</>;
  } else if (status.kind === "error") {
    text = (
      <>
        <span className="text-red">The search model could not load: {status.message}</span>{" "}
        <button type="button" onClick={onRetry} className="underline underline-offset-2 hover:text-red">
          Retry
        </button>
      </>
    );
  } else if (status.kind === "loading" && status.total > 0) {
    text = (
      <>
        {status.note ? `${status.note}. ` : ""}Downloading the search model, once per browser:{" "}
        <span className="tabular-nums">
          {mb(status.loaded)} of {mb(status.total)} MB
        </span>
      </>
    );
  } else {
    text = <>{status.kind === "loading" && status.note ? `${status.note}. ` : ""}Starting the search model…</>;
  }
  return (
    <p className="text-xs text-grey-700" role="status" aria-live="polite">
      {text} Your question is turned into numbers on this device before it is searched.
    </p>
  );
}
