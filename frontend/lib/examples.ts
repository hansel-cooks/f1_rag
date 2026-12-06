// Saved answers for the example questions, shown before a visitor connects a model.
// Generated with the real /ask pipeline by scripts/make_example_answers.py; every citation
// in them was validated by the server when they were made. They are labelled as saved
// examples on the page and never presented as a live answer.
import data from "./examples.json";
import type { AskResponse } from "./api";

export type SavedTurn = { question: string; response: AskResponse };
export type SavedExample = { question: string; turns: SavedTurn[] };

/** Date the saved answers were generated (YYYY-MM-DD). */
export const EXAMPLES_DATE: string = data.generated_at;

export const SAVED_EXAMPLES: SavedExample[] = data.chats.map((c) => {
  const turns = c.turns as unknown as SavedTurn[];
  return { question: turns[0].question, turns };
});
