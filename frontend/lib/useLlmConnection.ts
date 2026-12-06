"use client";

// The user's own LLM provider connection. The key lives only in this tab's memory (React state):
// never localStorage, sessionStorage, cookies, URLs or analytics. It is dropped on Disconnect,
// on page reload or close, and after IDLE_MS without a question.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  getProviders,
  listModels,
  type LlmCredential,
  type ModelInfo,
  type ProviderInfo,
  type ProvidersResponse,
} from "./api";

export const IDLE_MS = 30 * 60 * 1000;

export type Connection =
  | { kind: "none"; expired?: boolean }
  | { kind: "checking"; provider: ProviderInfo }
  | { kind: "error"; provider: ProviderInfo; error: ApiError }
  | { kind: "connected"; provider: ProviderInfo; models: ModelInfo[]; model: string };

function pickModel(p: ProviderInfo, models: ModelInfo[]): string {
  if (p.default_model && models.some((m) => m.id === p.default_model)) return p.default_model;
  // never preselect a model the provider marks as paid
  return (models.find((m) => m.free === true) ?? models.find((m) => m.free !== false))?.id ?? "";
}

export function useLlmConnection() {
  const [catalog, setCatalog] = useState<ProvidersResponse | null>(null);
  const [catalogError, setCatalogError] = useState<ApiError | null>(null);
  const [conn, setConn] = useState<Connection>({ kind: "none" });
  const key = useRef<string>("");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const ctl = new AbortController();
    getProviders(ctl.signal)
      .then(setCatalog)
      .catch((e) => {
        if (!(e instanceof DOMException)) setCatalogError(e instanceof ApiError ? e : null);
      });
    return () => ctl.abort();
  }, []);

  const disconnect = useCallback((expired = false) => {
    key.current = "";
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    setConn({ kind: "none", expired });
  }, []);

  const touch = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => disconnect(true), IDLE_MS);
  }, [disconnect]);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
    key.current = "";
  }, []);

  const connect = useCallback(
    async (provider: ProviderInfo, apiKey: string) => {
      const k = apiKey.trim();
      setConn({ kind: "checking", provider });
      try {
        const res = await listModels(provider.id, k);
        if (res.models.length === 0) {
          throw new ApiError("llm_no_models", "This key has no models that can return structured answers.", 0, null, null);
        }
        key.current = k;
        setConn({ kind: "connected", provider, models: res.models, model: pickModel(provider, res.models) });
        touch();
      } catch (e) {
        key.current = "";
        const err = e instanceof ApiError ? e : new ApiError("client_error", String(e), 0, null, null);
        setConn({ kind: "error", provider, error: err });
      }
    },
    [touch],
  );

  const setModel = useCallback((model: string) => {
    setConn((c) => (c.kind === "connected" ? { ...c, model } : c));
  }, []);

  /** The credential for one request, or undefined when not connected. Resets the idle timer. */
  const credential = useCallback((): LlmCredential | undefined => {
    if (conn.kind !== "connected" || !key.current || !conn.model) return undefined;
    touch();
    return { provider: conn.provider.id, model: conn.model, apiKey: key.current };
  }, [conn, touch]);

  return { catalog, catalogError, conn, connect, disconnect, setModel, credential };
}
