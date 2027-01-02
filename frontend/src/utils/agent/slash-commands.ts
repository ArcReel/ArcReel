import type { SkillReference } from "@/types";

// Keep selections outside the edited range. Matching text elsewhere never creates a reference.
export function editSkillRefs(before: string, after: string, refs?: SkillReference[], cursor = after.length): SkillReference[] {
  if (!refs?.length) return [];
  const delta = after.length - before.length;
  const maxLeft = Math.max(0, delta > 0 ? cursor - delta : cursor);
  let left = 0;
  while (left < maxLeft && before[left] === after[left]) left++;
  let right = before.length;
  while (right > left && right + delta > left && before[right - 1] === after[right + delta - 1]) right--;
  return refs.flatMap(ref => {
    if (ref.start < right && ref.end > left) return [];
    const offset = ref.start >= right ? delta : 0;
    const start = ref.start + offset;
    const end = ref.end + offset;
    if ((start && !/\s/.test(after[start - 1])) || (end < after.length && !/\s/.test(after[end]))) return [];
    return [{ ...ref, start, end }];
  });
}

export function submittedSkillRefs(text: string, refs?: SkillReference[]) {
  const leading = text.length - text.trimStart().length;
  return refs?.map(({ skill_id, start, end }) => ({ skill_id, start: start - leading, end: end - leading }));
}

export function isCompactCommand(text: string, engineKind?: string): boolean {
  const pattern = engineKind === "codex" ? /^\/compact$/i : /^\/compact(?:\s|$)/i;
  return pattern.test(text.trim());
}
