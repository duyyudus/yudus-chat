/** Answers to the model's questions (the question tool). */

export interface QuestionOption {
  label: string;
  description?: string;
}

/** The answer as the model gets it: the options picked, in the order shown, then the user's own
 * words. */
export function answerText(options: QuestionOption[], picked: string[], own: string): string {
  const chosen = options.map((o) => o.label).filter((l) => picked.includes(l));
  return [chosen.join(", "), own.trim()].filter(Boolean).join("\n");
}
