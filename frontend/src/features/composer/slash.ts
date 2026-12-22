/** Picking a skill in the message box: `/name` at its start. The backend finds the skill
 * again from the text that is sent (skills.py, `picked`), so typing the name works as well. */

export interface SlashSkill {
  name: string;
  description: string;
  /** From the folder the chat works in, not the app's own. */
  inFolder?: boolean;
}

/** What was typed after the slash, while the box holds nothing but that; else null. */
export function slashQuery(text: string): string | null {
  const m = /^\/(\S*)$/.exec(text);
  return m ? m[1]! : null;
}

/** The skills whose name has `query` in it, those starting with it first. */
export function matchSkills(skills: SlashSkill[], query: string): SlashSkill[] {
  const q = query.toLowerCase();
  const at = (s: SlashSkill) => s.name.toLowerCase().indexOf(q);
  return skills
    .filter((s) => at(s) >= 0)
    .sort((a, b) => Number(at(a) > 0) - Number(at(b) > 0) || a.name.localeCompare(b.name));
}
