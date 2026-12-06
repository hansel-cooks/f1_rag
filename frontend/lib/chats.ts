// Saved chats, kept in this browser's localStorage only. The server stores no conversations:
// each question is sent with the previous questions of its chat (never the answers).
// API keys are never part of a chat (they live in tab memory, see useLlmConnection.ts).
import { useCallback, useEffect, useState } from "react";
import type { AskResponse } from "./api";

export const STORAGE_KEY = "racecontrol.chats.v1";
export const MAX_CHATS = 30;
export const MAX_TURNS_PER_CHAT = 30;
/** Earlier questions sent with a new one (the API accepts at most 4). */
export const HISTORY_SENT = 4;

export type Turn = {
  id: string;
  question: string;
  askedAt: number;
  response?: AskResponse;
  error?: { code: string; message: string };
  /** Set on saved example answers (see examples.ts): the date they were generated. */
  saved?: string;
};

export type Chat = { id: string; title: string; created: number; updated: number; turns: Turn[] };

export function newId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

export function titleOf(question: string): string {
  const q = question.trim().replace(/\s+/g, " ");
  return q.length > 70 ? `${q.slice(0, 67)}…` : q;
}

function isChat(x: unknown): x is Chat {
  const c = x as Chat;
  return !!c && typeof c.id === "string" && typeof c.title === "string" && Array.isArray(c.turns);
}

function load(): Chat[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const data: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(data) ? data.filter(isChat) : [];
  } catch {
    return [];
  }
}

function save(chats: Chat[]): Chat[] {
  // newest first, bounded; if storage is full, drop the oldest chats until it fits
  let kept = [...chats].sort((a, b) => b.updated - a.updated).slice(0, MAX_CHATS);
  for (;;) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(kept));
      return kept;
    } catch {
      if (kept.length <= 1) return kept; // cannot save; keep in memory only
      kept = kept.slice(0, -1);
    }
  }
}

/** Questions sent as context for a new question in ``chat`` (oldest first). */
export function historyOf(chat: Chat | undefined): string[] {
  return (chat?.turns ?? []).map((t) => t.question).slice(-HISTORY_SENT);
}

export function useChats() {
  const [chats, setChats] = useState<Chat[]>([]);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    setChats(load());
    setLoaded(true);
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEY) setChats(load()); // another tab changed them
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const update = useCallback((fn: (prev: Chat[]) => Chat[]) => {
    setChats((prev) => save(fn(prev)));
  }, []);

  /** Add a turn (creating the chat when ``chatId`` is new); returns nothing. */
  const addTurn = useCallback(
    (chatId: string, turn: Turn) =>
      update((prev) => {
        const now = Date.now();
        const existing = prev.find((c) => c.id === chatId);
        if (!existing) {
          return [{ id: chatId, title: titleOf(turn.question), created: now, updated: now, turns: [turn] }, ...prev];
        }
        const turns = [...existing.turns, turn].slice(-MAX_TURNS_PER_CHAT);
        return prev.map((c) => (c.id === chatId ? { ...c, turns, updated: now } : c));
      }),
    [update],
  );

  const finishTurn = useCallback(
    (chatId: string, turnId: string, patch: Pick<Turn, "response" | "error">) =>
      update((prev) =>
        prev.map((c) =>
          c.id === chatId ? { ...c, turns: c.turns.map((t) => (t.id === turnId ? { ...t, ...patch } : t)) } : c,
        ),
      ),
    [update],
  );

  const removeTurn = useCallback(
    (chatId: string, turnId: string) =>
      update((prev) =>
        prev
          .map((c) => (c.id === chatId ? { ...c, turns: c.turns.filter((t) => t.id !== turnId) } : c))
          .filter((c) => c.turns.length > 0),
      ),
    [update],
  );

  /** Add a whole chat (a saved example), replacing any chat with the same id. */
  const addChat = useCallback(
    (chat: Chat) => update((prev) => [chat, ...prev.filter((c) => c.id !== chat.id)]),
    [update],
  );

  const deleteChat = useCallback((chatId: string) => update((prev) => prev.filter((c) => c.id !== chatId)), [update]);
  const deleteAll = useCallback(() => update(() => []), [update]);

  return { chats, loaded, addChat, addTurn, finishTurn, removeTurn, deleteChat, deleteAll };
}
