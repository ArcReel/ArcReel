
export const SOURCE_FILE_EXTENSIONS = [".txt", ".md", ".docx", ".epub", ".pdf"] as const;

export const SOURCE_FILE_ACCEPT = SOURCE_FILE_EXTENSIONS.join(",");

export const SOURCE_FILE_FORMATS_LABEL = SOURCE_FILE_EXTENSIONS.map((e) =>
  e.replace(/^\./, "").toUpperCase(),
).join(" · ");

export function episodeSourceCharCount(text: string): number {
  return Array.from(text).length;
}
