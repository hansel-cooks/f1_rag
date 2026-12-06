"use client";

// Wakes the API as soon as the page opens and reports whether it is up. The free host
// stops the API after a quiet spell; the first request then takes up to about a minute.
import { useEffect, useState } from "react";
import { API_BASE } from "./api";

export type ServerState = "checking" | "waking" | "up" | "down";

/** Time after which a pending health check is shown as "waking up". */
export const SLOW_MS = 2500;
const ATTEMPTS = 6;
const RETRY_MS = 5000;

export function useServerStatus(): ServerState {
  const [state, setState] = useState<ServerState>("checking");

  useEffect(() => {
    let done = false;
    const ctl = new AbortController();
    const slow = setTimeout(() => {
      if (!done) setState("waking");
    }, SLOW_MS);
    (async () => {
      for (let i = 0; i < ATTEMPTS && !done; i++) {
        try {
          const res = await fetch(`${API_BASE}/api/v1/health`, { signal: ctl.signal, cache: "no-store" });
          if (res.ok) {
            done = true;
            setState("up");
            return;
          }
        } catch {
          if (ctl.signal.aborted) return;
        }
        await new Promise((r) => setTimeout(r, RETRY_MS));
      }
      if (!done) {
        done = true;
        setState("down");
      }
    })();
    return () => {
      done = true;
      ctl.abort();
      clearTimeout(slow);
    };
  }, []);

  return state;
}
