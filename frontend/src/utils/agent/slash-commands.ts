export function isCompactCommand(text: string, engineKind?: string): boolean {
  const pattern = engineKind === "codex" ? /^\/compact$/i : /^\/compact(?:\s|$)/i;
  return pattern.test(text.trim());
}
