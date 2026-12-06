"use client";

// Comparable decisions: incidents whose facts are most like the cited decision's, with how
// they were decided. Matching uses the facts only (never the outcome), so the outcomes can
// be compared side by side. Records come from the API as stored; nothing here is generated.
import { useEffect, useState } from "react";
import {
  ApiError,
  CATEGORY_LABEL,
  OUTCOME_LABEL,
  getSimilar,
  type SimilarIncidents,
} from "@/lib/api";

type State =
  | { kind: "loading" }
  | { kind: "ready"; data: SimilarIncidents }
  | { kind: "error"; message: string };

export function Precedents({ incidentId, label }: { incidentId: number; label: string }) {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const ctl = new AbortController();
    setState({ kind: "loading" });
    getSimilar(incidentId, 5, ctl.signal)
      .then((data) => setState({ kind: "ready", data }))
      .catch((e) => {
        if (ctl.signal.aborted) return;
        setState({ kind: "error", message: e instanceof ApiError ? e.message : String(e) });
      });
    return () => ctl.abort();
  }, [incidentId]);

  return (
    <section aria-label="Comparable decisions">
      <h2 className="font-display text-xl font-semibold uppercase tracking-wide">Comparable decisions</h2>
      <p className="mt-1 text-sm text-grey-700">
        Decisions with the most similar facts to <span className="font-semibold text-navy">{label}</span>, and how
        the stewards decided them. Matched on the facts only, never on the outcome.
      </p>
      {state.kind === "loading" && (
        <div role="status" className="mt-3">
          <div className="h-0.5 overflow-hidden bg-grey-100">
            <div className="pulse-bar h-full w-full bg-red" />
          </div>
          <p className="mt-2 text-sm text-grey-700">Finding comparable decisions…</p>
        </div>
      )}
      {state.kind === "error" && (
        <p role="alert" className="mt-3 text-sm text-grey-700">
          Comparable decisions could not be loaded: {state.message}
        </p>
      )}
      {state.kind === "ready" && state.data.items.length === 0 && (
        <p className="mt-3 text-sm text-grey-700">No comparable decisions in the indexed seasons.</p>
      )}
      {state.kind === "ready" && state.data.items.length > 0 && (
        <>
          <div className="mt-3 overflow-x-auto rounded border border-grey-300 bg-white">
            <table className="w-full text-sm">
              <thead className="bg-navy-grad text-left text-white">
                <tr>
                  <th scope="col" className="px-3 py-2 font-semibold">Event</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Driver</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Facts</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Outcome</th>
                  <th scope="col" className="px-3 py-2 font-semibold">Match</th>
                </tr>
              </thead>
              <tbody>
                {state.data.items.map((p) => (
                  <tr key={p.id} className="border-t border-grey-100 align-top odd:bg-white even:bg-grey-50">
                    <td className="px-3 py-1.5">
                      <a
                        href={/^https:\/\//.test(p.source.url) ? p.source.url : undefined}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="underline decoration-grey-300 underline-offset-2 hover:decoration-red"
                      >
                        {p.event_name}
                        <span className="sr-only"> (decision PDF, opens in a new tab)</span>
                      </a>
                      {p.session && <span className="block text-xs text-grey-500">{p.session}</span>}
                    </td>
                    <td className="px-3 py-1.5">{p.drivers.join(", ") || "–"}</td>
                    <td className="px-3 py-1.5">
                      <span className="block min-w-48">{p.fact_summary}</span>
                      <span className="text-xs text-grey-500">{CATEGORY_LABEL[p.category] ?? p.category}</span>
                    </td>
                    <td className="px-3 py-1.5 whitespace-nowrap">
                      <span className="font-semibold">{OUTCOME_LABEL[p.outcome ?? ""] ?? p.outcome ?? "–"}</span>
                      {p.penalties.map((t) => (
                        <span key={t} className="block text-xs text-grey-700">
                          {t}
                        </span>
                      ))}
                    </td>
                    <td className="px-3 py-1.5">
                      <span className="font-mono tabular-nums">{Math.round(p.fact_similarity * 100)}%</span>
                      <span className="block text-xs text-grey-500">
                        {[
                          p.same_category ? "same type" : null,
                          p.shared_articles.length ? `same article ${p.shared_articles.join(", ").replace(/:/g, " ")}` : null,
                          p.same_event ? "same event" : null,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs text-grey-500">
            Match = similarity of the decisions&apos; fact text. Ranking adds a little for the same incident type and
            the same cited article. Similar facts do not mean the cases were equal; read the decisions.
          </p>
        </>
      )}
    </section>
  );
}
