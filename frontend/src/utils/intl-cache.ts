export function createIntlFormatterCache<TFormatter>(
  build: (lang: string | undefined) => TFormatter,
): (lang: string | undefined) => TFormatter;
export function createIntlFormatterCache<TFormatter, TOptions>(
  build: (lang: string | undefined, options: TOptions) => TFormatter,
): (lang: string | undefined, options: TOptions) => TFormatter;
export function createIntlFormatterCache<TFormatter, TOptions = undefined>(
  build: (lang: string | undefined, options?: TOptions) => TFormatter,
) {
  const cache = new Map<string, TFormatter>();
  return (lang: string | undefined, options?: TOptions): TFormatter => {
    const key = options === undefined ? (lang ?? "") : `${lang ?? ""}|${JSON.stringify(options)}`;
    let fmt = cache.get(key);
    if (!fmt) {
      try {
        fmt = build(lang, options);
      } catch {
        fmt = build(undefined, options);
      }
      cache.set(key, fmt);
    }
    return fmt;
  };
}
