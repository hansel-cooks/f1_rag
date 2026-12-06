"use client";

import { useEffect, useRef, useState } from "react";
import { ApiError, ask, KIND_LABEL, type AskResponse, type Citation } from "@/lib/api";
import { useEmbedder, type EmbedStatus } from "@/lib/useEmbedder";
import { expandAbbreviations } from "@/lib/acronyms";
import { useLlmConnection } from "@/lib/useLlmConnection";
import { ModelPanel } from "./ModelPanel";

const EXAMPLES = [
  "Under the 2025 rules, when may a driver rejoin the track after leaving it?",
  "What does the driving standards guidance say about more than one change of direction?",
  "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?",
];

type State =
  | { kind: "idle" }
  | { kind: "loading"; started: number }
  | { kind: "error"; error: ApiError }
  | { kind: "done"; data: AskResponse };

export default function AskPage() {
  const [question, setQuestion] = useState("");
  const [season, setSeason] = useState("");
  const [asOf, setAsOf] = useState("");
  const [state, setState] = useState<State>({ kind: "idle" });
  const [open, setOpen] = useState<Citation | null>(null);
  const abort = useRef<AbortController | null>(null);
  const embedder = useEmbedder();
  const llm = useLlmConnection();

  const tooShort = question.trim().length < 3;

  async function submit(q = question) {
    if (q.trim().length < 3 || state.kind === "loading") return;
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    setState({ kind: "loading", started: Date.now() });
    try {
      let queryEmbedding;
      try {
        queryEmbedding = await embedder.embed(expandAbbreviations(q.trim()));
      } catch (e) {
        throw new ApiError("embedding_error", `The search model in your browser failed: ${String(e)}`, 0, null, null);
      }
      if (ctl.signal.aborted) throw new DOMException("Aborted", "AbortError");
      const data = await ask(
        {
          question: q.trim(),
          season: season ? Number(season) : undefined,
          asOf: asOf || undefined,
          queryEmbedding,
          llm: llm.credential(),
        },
        ctl.signal,
      );
      setState({ kind: "done", data });
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") {
        setState({ kind: "idle" });
      } else if (e instanceof ApiError) {
        setState({ kind: "error", error: e });
      } else {
        setState({ kind: "error", error: new ApiError("client_error", String(e), 0, null, null) });
      }
    }
  }

  return (
    <>
      <header className="bg-navy text-white">
        <div className="mx-auto flex max-w-5xl items-end justify-between gap-4 px-5 pt-5 pb-4">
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

      <main className="mx-auto max-w-5xl px-5 py-8">
        <div className="mb-6">
          <ModelPanel llm={llm} />
        </div>
        <form
          className="grid gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <label htmlFor="q" className="font-display text-xl font-semibold uppercase tracking-wide">
            Ask the regulations
          </label>
          <textarea
            id="q"
            rows={3}
            maxLength={1000}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                void submit();
              }
            }}
            placeholder="For example: when may a driver rejoin the track after leaving it?"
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
              {state.kind === "loading" && (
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
                disabled={tooShort || state.kind === "loading"}
                className="rounded bg-red px-5 py-2 font-display text-lg font-semibold uppercase tracking-wide text-white hover:bg-red-dark disabled:cursor-not-allowed disabled:bg-grey-300 disabled:text-grey-700"
              >
                {state.kind === "loading" ? "Working" : "Ask"}
              </button>
            </div>
          </div>
          <p id="q-help" className="text-sm text-grey-700">
            {llm.conn.kind === "connected"
              ? `Your question and the matching passages are sent to ${llm.conn.provider.label} with your key. `
              : llm.catalog?.byok === "required"
                ? "No language model is connected: you will get the matching sources without a written answer. "
                : "Questions are sent to this server's configured language model (Google Gemini free tier may use them to improve its products). "}
            Do not enter personal or confidential information. Ctrl+Enter submits.
          </p>
          <EmbedStatusLine status={embedder.status} onRetry={embedder.retry} />
        </form>

        <section aria-live="polite" aria-busy={state.kind === "loading"} className="mt-8">
          {state.kind === "idle" && <Idle onPick={(q) => { setQuestion(q); void submit(q); }} />}
          {state.kind === "loading" && <Loading started={state.started} modelReady={embedder.status.kind === "ready"} />}
          {state.kind === "error" && <ErrorBox error={state.error} />}
          {state.kind === "done" && <Result data={state.data} onOpen={setOpen} />}
        </section>
      </main>

      <CitationDrawer citation={open} onClose={() => setOpen(null)} />
    </>
  );
}

function Idle({ onPick }: { onPick: (q: string) => void }) {
  return (
    <div className="border-t border-grey-300 pt-5">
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
        without an answer.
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
    text = (
      <>
        Search model ready in your browser ({status.device === "webgpu" ? "WebGPU" : "CPU, WebAssembly"}).
      </>
    );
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

function Loading({ started, modelReady }: { started: number; modelReady: boolean }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const secs = Math.max(0, Math.round((now - started) / 1000));
  return (
    <div role="status" className="fade-in">
      <div className="h-1 overflow-hidden bg-grey-100">
        <div className="pulse-bar h-full w-full bg-red" />
      </div>
      <p className="mt-3 text-grey-700">
        {modelReady ? "" : "Waiting for the search model to finish loading. "}
        Searching regulations and decisions, then checking the answer&apos;s citations. This usually takes
        30 to 60 seconds. <span className="tabular-nums">{secs} s</span>
      </p>
    </div>
  );
}

function ErrorBox({ error }: { error: ApiError }) {
  const hint: Record<string, string> = {
    network_error: "Is the API running? Start it from backend/ with uvicorn.",
    index_unavailable: "The search index or embedding model is not available on the server.",
    llm_unavailable: "All language model providers are unavailable or out of quota.",
    schema_error: "The question must be between 3 and 1000 characters.",
    embedding_error: "Reload the page. If it keeps failing, your browser may block WebAssembly or storage.",
    embedding_required: "The server needs the browser search model. Reload the page.",
    embedding_model_mismatch: "The site was updated. Reload the page to get the current search model.",
    embedding_invalid: "The browser search model produced an unexpected result. Reload the page.",
    llm_model_invalid: "Pick a model from the list after connecting.",
    byok_disabled: "This server does not accept your own API keys.",
  };
  return (
    <div role="alert" className="fade-in rounded border border-red bg-white p-4">
      <p className="font-display text-lg font-semibold uppercase tracking-wide text-red">Request failed</p>
      <p className="mt-1">{error.message}</p>
      {hint[error.code] && <p className="mt-1 text-grey-700">{hint[error.code]}</p>}
      {error.retryAfter && <p className="mt-1 text-grey-700">Try again in about {error.retryAfter} s.</p>}
      <p className="mt-2 font-mono text-xs text-grey-500">
        {error.code}
        {error.status ? ` · HTTP ${error.status}` : ""}
        {error.traceId ? ` · trace ${error.traceId}` : ""}
      </p>
    </div>
  );
}

function Result({ data, onOpen }: { data: AskResponse; onOpen: (c: Citation) => void }) {
  const byId = new Map(data.citations.map((c) => [c.id, c]));
  const claims = data.mode === "answer" ? (data.answer?.claims ?? []) : [];
  return (
    <div className="fade-in grid gap-6">
      {data.mode === "evidence_only" && (
        <Banner title="Sources only, no answer">
          {data.model === null && data.warnings.some((w) => w.startsWith("No language model"))
            ? "No language model is connected, so the sources the search found are listed below. Connect a model provider above to get a written answer with checked citations."
            : "A checked answer could not be produced, so the sources the search found are listed below. Read them directly; they have not been summarised."}
        </Banner>
      )}
      {data.mode === "insufficient_evidence" && (
        <Banner title="Not enough evidence">
          The indexed documents do not contain enough relevant material to answer this question.
        </Banner>
      )}

      {claims.length > 0 && (
        <section>
          <h2 className="font-display text-xl font-semibold uppercase tracking-wide">Answer</h2>
          <ol className="mt-2 grid gap-3">
            {claims.map((cl, i) => (
              <li key={i} className="rounded border border-grey-100 bg-white px-4 py-3 shadow-sm">
                <p>{cl.text}</p>
                <p className="mt-2 flex flex-wrap gap-2">
                  {cl.citations.map((id) => {
                    const c = byId.get(id);
                    if (!c) return null; // never render a citation the backend did not return
                    return (
                      <button
                        key={id}
                        type="button"
                        onClick={() => onOpen(c)}
                        className="rounded-sm border border-navy px-2 py-0.5 font-mono text-xs hover:bg-navy hover:text-white"
                        aria-label={`Open source ${id}: ${c.source}`}
                      >
                        {id} · {shortSource(c)}
                      </button>
                    );
                  })}
                </p>
              </li>
            ))}
          </ol>
          {data.answer?.missing_information && (
            <p className="mt-3 text-sm text-grey-700">
              <span className="font-semibold">Not covered by the sources: </span>
              {data.answer.missing_information}
            </p>
          )}
        </section>
      )}

      {data.warnings.length > 0 && (
        <section aria-label="Warnings" className="rounded border border-amber-ink/30 bg-amber-bg px-4 py-3">
          <h2 className="font-display text-base font-semibold uppercase tracking-wide text-amber-ink">
            Read with care
          </h2>
          <ul className="mt-1 list-disc pl-5 text-sm text-amber-ink">
            {data.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </section>
      )}

      {data.citations.length > 0 && (
        <section>
          <h2 className="font-display text-xl font-semibold uppercase tracking-wide">
            {data.mode === "answer" ? "Cited sources" : "Retrieved sources"}
          </h2>
          <div className="mt-2 overflow-x-auto rounded border border-grey-300 bg-white">
            <table className="w-full text-sm">
              <thead className="bg-navy text-left text-white">
                <tr>
                  <th scope="col" className="px-3 py-2 font-semibold">Ref</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Type</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Source</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Page</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Published</th>
                </tr>
              </thead>
              <tbody>
                {data.citations.map((c) => (
                  <tr key={c.id} className="border-t border-grey-100 odd:bg-white even:bg-grey-50">
                    <td className="px-3 py-1.5 font-mono">
                      <button
                        type="button"
                        onClick={() => onOpen(c)}
                        className="underline decoration-grey-300 underline-offset-2 hover:decoration-red"
                      >
                        {c.id}
                      </button>
                    </td>
                    <td className="px-3 py-1.5 whitespace-nowrap">{KIND_LABEL[c.kind] ?? c.kind}</td>
                    <td className="px-3 py-1.5">
                      {c.source}
                      {c.is_synthetic && <SyntheticTag />}
                    </td>
                    <td className="px-3 py-1.5 tabular-nums">{c.page ?? "–"}</td>
                    <td className="px-3 py-1.5 whitespace-nowrap tabular-nums">{c.issue_published_at ?? "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <footer className="border-t border-grey-300 pt-3 text-xs text-grey-700">
        <p>{data.notice}</p>
        <p className="mt-1 font-mono text-grey-500">
          {data.model ? `${data.model.provider} ${data.model.model} · ${data.model.attempts} attempt(s) · ` : ""}
          {(data.latency_ms / 1000).toFixed(1)} s · {data.coverage.evidence_considered} passages considered
          {data.coverage.season ? ` · season ${data.coverage.season}` : ""}
          {data.coverage.event ? ` · ${data.coverage.event}` : ""}
          {data.coverage.driver ? ` · ${data.coverage.driver}` : ""}
          {data.trace_id ? ` · trace ${data.trace_id}` : ""}
        </p>
      </footer>
    </div>
  );
}

function Banner({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded border border-grey-300 bg-white px-4 py-3">
      <p className="font-display text-lg font-semibold uppercase tracking-wide">{title}</p>
      <p className="text-grey-700">{children}</p>
    </div>
  );
}

function SyntheticTag() {
  return (
    <span className="ml-2 rounded-sm bg-navy px-1.5 py-0.5 text-[11px] font-semibold uppercase text-white">
      Synthetic test record, not an FIA document
    </span>
  );
}

function shortSource(c: Citation): string {
  if (c.article_path) return c.article_path.replace(":", " ");
  if (c.event_name) return c.event_name;
  return KIND_LABEL[c.kind] ?? c.kind;
}

function CitationDrawer({ citation, onClose }: { citation: Citation | null; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (citation && !d.open) d.showModal();
    if (!citation && d.open) d.close();
  }, [citation]);

  const c = citation;
  const safeUrl = c && /^https:\/\//.test(c.url) ? c.url : null;
  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose(); // click on the backdrop
      }}
      aria-labelledby="drawer-title"
      className="drawer m-0 ml-auto h-dvh max-h-dvh w-full max-w-xl bg-white p-0 text-navy shadow-xl"
    >
      {c && (
        <div className="flex h-full flex-col">
          <div className="flex items-start justify-between gap-3 bg-navy px-5 py-4 text-white">
            <div>
              <p className="font-mono text-xs text-grey-300">
                {c.id} · {KIND_LABEL[c.kind] ?? c.kind}
              </p>
              <h2 id="drawer-title" className="font-display text-2xl font-semibold leading-tight">
                {c.source}
              </h2>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="rounded border border-grey-500 px-3 py-1 text-sm hover:bg-navy-2"
              autoFocus
            >
              Close
            </button>
          </div>
          <div className="h-1 bg-red" aria-hidden="true" />
          <div className="grid flex-1 content-start gap-4 overflow-y-auto px-5 py-4">
            {c.is_synthetic && (
              <p className="rounded bg-navy px-3 py-2 text-sm font-semibold text-white">
                Synthetic test record. This is not an FIA document.
              </p>
            )}
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              {c.section && <Row k="Section" v={c.section} />}
              {c.article_path && <Row k="Article" v={c.article_path.replace(":", " ")} />}
              {c.issue && <Row k="Issue" v={c.issue} />}
              {c.event_name && <Row k="Event" v={c.event_name} />}
              {c.issue_published_at && <Row k="Published" v={c.issue_published_at} />}
              {c.effective_date_status && (
                <Row
                  k="Effective date"
                  v={
                    c.effective_date_status === "unverified"
                      ? "Not verified (only the publication date is known)"
                      : c.effective_date_status
                  }
                />
              )}
              {c.same_text_issues.length > 1 && (
                <Row k="Same wording in" v={`Issues ${c.same_text_issues.join(", ")}`} />
              )}
              <Row k={c.pages.length > 1 ? "Pages" : "Page"} v={c.pages.length ? c.pages.join(", ") : "–"} />
            </dl>
            <figure>
              <figcaption className="text-xs font-semibold uppercase tracking-wide text-grey-500">
                Excerpt from the document
              </figcaption>
              <blockquote className="mt-1 whitespace-pre-wrap rounded border border-grey-100 bg-grey-50 px-3 py-2 text-sm leading-relaxed">
                {c.excerpt}
              </blockquote>
            </figure>
            {safeUrl ? (
              <a
                href={safeUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="justify-self-start rounded bg-red px-4 py-2 font-semibold text-white hover:bg-red-dark"
              >
                Open the original PDF{c.page ? ` at page ${c.page}` : ""}
                <span className="sr-only"> (opens in a new tab)</span>
              </a>
            ) : (
              <p className="text-sm text-grey-700">No public link for this record.</p>
            )}
          </div>
        </div>
      )}
    </dialog>
  );
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <>
      <dt className="font-semibold text-grey-700">{k}</dt>
      <dd>{v}</dd>
    </>
  );
}
