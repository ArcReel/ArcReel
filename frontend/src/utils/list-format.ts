import { createIntlFormatterCache } from "./intl-cache";

const getFormatter = createIntlFormatterCache(
  (lang) => new Intl.ListFormat(lang, { style: "narrow", type: "conjunction" }),
);

export function formatNameList(items: string[], lang: string): string {
  return getFormatter(lang).format(items);
}
