"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, ask, type Citation } from "@/lib/api";
import { useEmbedder, type EmbedStatus } from "@/lib/useEmbedder";
import { expandAbbreviations } from "@/lib/acronyms";
import { useLlmConnection } from "@/lib/useLlmConnection";
import { historyOf, newId, useChats, type Chat, type Turn } from "@/lib/chats";
import { EXAMPLES_DATE, SAVED_EXAMPLES, type SavedExample } from "@/lib/examples";
import { useServerStatus, type ServerState } from "@/lib/useServerStatus";
import { ModelPanel } from "./ModelPanel";
import { CitationDrawer, ErrorBox, Loading, Result, precedentSource } from "./Answer";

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
  const server = useServerStatus();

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

  /** Example questions: asked live with a connected model, otherwise the saved answer opens. */
  function pickExample(ex: SavedExample) {
    if (llm.conn.kind === "connected") {
      void submit(ex.question);
      return;
    }
    const now = Date.now();
    store.addChat({
      id: activeId,
      title: ex.question,
      created: now,
      updated: now,
      turns: ex.turns.map((t) => ({
        id: newId(),
        question: t.question,
        askedAt: now,
        response: t.response,
        saved: EXAMPLES_DATE,
      })),
    });
    input.current?.focus();
  }

  // keep the newest turn in view
  const end = useRef<HTMLDivElement>(null);
  const lastTurnId = turns.at(-1)?.id;
  useEffect(() => {
    if (lastTurnId) end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [lastTurnId, pending]);

  return (
    <>
      <header className="bg-header text-white">
        <div className="mx-auto max-w-6xl px-5 pt-7 pb-6">
          <p className="font-display text-4xl font-bold uppercase leading-none tracking-wide sm:text-5xl">
            RaceControl <span className="text-red">AI</span>
          </p>
          <p className="mt-3 max-w-3xl text-base text-white/90 sm:text-lg">
            Ask about F1 rules and stewards&apos; decisions. Every sentence of an answer cites a source the server
            has checked, and comparable past decisions are shown side by side.
          </p>
          <p className="mt-2 text-xs text-grey-300">
            Independent analysis of public FIA documents. Not an official steward and not affiliated with the FIA or
            Formula 1.
          </p>
        </div>
        <div className="stripe-red h-1" aria-hidden="true" />
      </header>
      <ServerBanner state={server} />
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
            {turns.length === 0 && !busy && <Idle live={llm.conn.kind === "connected"} onPick={pickExample} />}
            {turns.map((t, i) => (
              <TurnView
                key={t.id}
                turn={t}
                index={i}
                pending={pending?.turnId === t.id ? pending : null}
                modelReady={embedder.status.kind === "ready"}
                onOpen={setOpen}
                precedents={
                  !turns
                    .slice(0, i)
                    .some((p) => precedentSource(p.response)?.incident_id === precedentSource(t.response)?.incident_id)
                }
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
                  className="bg-red-grad rounded px-6 py-2 font-display text-lg font-semibold uppercase tracking-wider text-white shadow-sm hover:brightness-110 disabled:cursor-not-allowed disabled:bg-none disabled:bg-grey-300 disabled:text-grey-700 disabled:shadow-none disabled:hover:brightness-100"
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
  precedents,
}: {
  turn: Turn;
  index: number;
  pending: Pending | null;
  modelReady: boolean;
  onOpen: (c: Citation) => void;
  precedents: boolean;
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
      {turn.saved && turn.response && <SavedNote date={turn.saved} model={turn.response.model} />}
      {pending ? (
        <Loading started={pending.started} modelReady={modelReady} />
      ) : turn.response ? (
        <Result data={turn.response} onOpen={onOpen} precedents={precedents} />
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
        className="bg-navy-grad w-full rounded px-4 py-2 font-display text-lg font-semibold uppercase tracking-wider text-white hover:brightness-125"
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
                className="bg-red-grad rounded px-2 py-0.5 font-semibold text-white hover:brightness-110"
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

function SavedNote({ date, model }: { date: string; model: { provider: string; model: string } | null }) {
  const when = new Date(`${date}T12:00:00Z`).toLocaleDateString(undefined, { dateStyle: "medium" });
  return (
    <p className="rounded border border-grey-300 bg-white px-3 py-2 text-sm text-grey-700">
      <span className="font-semibold text-navy">Saved example answer</span>, generated on {when}
      {model ? ` with ${model.provider} ${model.model}` : ""}. Its citations were checked by the server
      when it was made. Connect a model above to ask your own questions; follow-ups here are asked live.
    </p>
  );
}

function ServerBanner({ state }: { state: ServerState }) {
  if (state !== "waking" && state !== "down") return null;
  return (
    <div role="status" aria-live="polite" className="border-b border-grey-300 bg-white">
      <p className="mx-auto max-w-6xl px-5 py-2 text-sm text-grey-700">
        {state === "waking"
          ? "Starting the server. The free hosting pauses it when nobody is using it, so this can take up to a minute. The saved examples below work right away."
          : "The server is not responding. The saved examples below still work; try your own question again in a minute."}
      </p>
      {state === "waking" && <div className="pulse-bar h-0.5 bg-red" aria-hidden="true" />}
    </div>
  );
}

function Idle({ live, onPick }: { live: boolean; onPick: (ex: SavedExample) => void }) {
  return (
    <div>
      <h2 className="font-display text-lg font-semibold uppercase tracking-wide text-grey-700">Try</h2>
      <ul className="mt-2 grid gap-px overflow-hidden rounded border border-grey-300 bg-grey-300">
        {SAVED_EXAMPLES.map((ex) => (
          <li key={ex.question}>
            <button
              type="button"
              onClick={() => onPick(ex)}
              className="group flex w-full items-center justify-between gap-4 bg-white px-4 py-3 text-left text-navy transition-colors hover:bg-gradient-to-r hover:from-white hover:to-grey-100"
            >
              <span>{ex.question}</span>
              <span
                aria-hidden="true"
                className="font-display text-lg text-grey-500 transition-transform group-hover:translate-x-0.5 group-hover:text-red motion-reduce:transition-none"
              >
                →
              </span>
            </button>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-grey-700">
        {live
          ? "These are asked live with your connected model."
          : "Without a connected model these open a saved answer, so you can see what a full answer looks like."}
      </p>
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
