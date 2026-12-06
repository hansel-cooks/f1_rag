"use client";

import { useState } from "react";
import type { useLlmConnection } from "@/lib/useLlmConnection";

type Llm = ReturnType<typeof useLlmConnection>;

const KEY_HELP: Record<string, string> = {
  gemini: "Create a key in Google AI Studio.",
  groq: "Create a key in the Groq console.",
  openai: "Create a key on the OpenAI platform (API keys page).",
  anthropic: "Create a key in the Claude Console.",
  openrouter: "Create a key on openrouter.ai (Keys page).",
};

export function ModelPanel({ llm }: { llm: Llm }) {
  const { catalog, catalogError, conn } = llm;
  const [providerId, setProviderId] = useState("");
  const [key, setKey] = useState("");

  if (catalogError) {
    return (
      <p className="text-sm text-grey-700">Model providers could not be loaded: {catalogError.message}</p>
    );
  }
  if (!catalog) return <p className="text-sm text-grey-700">Loading model providers…</p>;
  if (catalog.byok === "off") return null;

  const providers = catalog.providers;
  const selected = providers.find((p) => p.id === (providerId || providers[0]?.id));

  if (conn.kind === "connected") {
    return (
      <section aria-label="Language model" className="rounded border border-grey-300 bg-white px-4 py-3">
        <div className="flex flex-wrap items-end gap-3">
          <p className="text-sm">
            <span className="font-semibold text-navy">Connected:</span> {conn.provider.label}
          </p>
          <div className="grid gap-1">
            <label htmlFor="llm-model" className="text-xs font-semibold text-grey-700">
              Model
            </label>
            <select
              id="llm-model"
              value={conn.model}
              onChange={(e) => llm.setModel(e.target.value)}
              className="max-w-xs rounded border border-grey-300 bg-white px-2 py-1 text-sm"
            >
              {conn.models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                  {m.free === true ? " (free)" : m.free === false ? " (paid)" : ""}
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            onClick={() => llm.disconnect()}
            className="ml-auto rounded border border-grey-500 px-3 py-1 text-sm font-semibold text-grey-700 hover:bg-grey-100"
          >
            Disconnect
          </button>
        </div>
        <p className="mt-2 text-xs text-grey-700">
          {conn.provider.data_note} Your key stays in this tab only and is forgotten after 30 minutes without a
          question. You are responsible for usage and charges on your {conn.provider.label} account.
        </p>
      </section>
    );
  }

  const checking = conn.kind === "checking";
  return (
    <section aria-label="Language model" className="rounded border border-grey-300 bg-white px-4 py-3">
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (selected && key.trim().length >= 8) {
            void llm.connect(selected, key).then(() => setKey(""));
          }
        }}
      >
        <div className="grid gap-1">
          <label htmlFor="llm-provider" className="text-xs font-semibold text-grey-700">
            Model provider
          </label>
          <select
            id="llm-provider"
            value={selected?.id ?? ""}
            onChange={(e) => setProviderId(e.target.value)}
            className="rounded border border-grey-300 bg-white px-2 py-1.5 text-sm"
          >
            {providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </div>
        <div className="grid min-w-48 flex-1 gap-1">
          <label htmlFor="llm-key" className="text-xs font-semibold text-grey-700">
            Your API key
          </label>
          <input
            id="llm-key"
            type="password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            autoComplete="off"
            spellCheck={false}
            aria-describedby="llm-help"
            className="w-full rounded border border-grey-300 bg-white px-2 py-1 font-mono text-sm"
          />
        </div>
        <button
          type="submit"
          disabled={checking || key.trim().length < 8}
          className="bg-navy-grad rounded px-4 py-1.5 text-sm font-semibold text-white hover:brightness-125 disabled:cursor-not-allowed disabled:bg-none disabled:bg-grey-300 disabled:text-grey-700 disabled:hover:brightness-100"
        >
          {checking ? "Checking key" : "Connect"}
        </button>
      </form>
      <div id="llm-help" className="mt-2 grid gap-1 text-xs text-grey-700">
        {conn.kind === "error" && (
          <p role="alert" className="text-red">
            {conn.error.message}
          </p>
        )}
        {conn.kind === "none" && conn.expired && (
          <p role="status">Disconnected after 30 minutes without a question. Enter the key again to reconnect.</p>
        )}
        <p>
          {selected ? `${KEY_HELP[selected.id] ?? ""} ${selected.data_note} ` : ""}
          {catalog.notice}
        </p>
        <p>
          {catalog.byok === "required"
            ? "Without a connected model you get the matching sources only; nothing is sent to a language model."
            : "Without your own key, this server's configured model is used."}
        </p>
      </div>
    </section>
  );
}
