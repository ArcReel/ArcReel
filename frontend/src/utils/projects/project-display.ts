export function getProjectDisplayName(
  rawTitle: string | null | undefined,
  untitledLabel: string,
): string {
  return rawTitle?.trim() || untitledLabel;
}
