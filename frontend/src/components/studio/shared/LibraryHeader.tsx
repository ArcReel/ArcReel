import { useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Search, X } from "lucide-react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";

export function LibraryHeader({
  leading,
  label,
  placeholder,
  query,
  search,
  actions,
  compact,
  children,
}: {
  leading?: ReactNode;
  label: string;
  placeholder: string;
  query: string;
  search: (value: string) => void;
  actions: ReactNode;
  compact?: boolean;
  children?: ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const input = useRef<HTMLInputElement>(null);
  return (
    <header
      className={cn(
        "max-h-[35dvh] shrink-0 space-y-4 overflow-auto max-md:space-y-2 max-md:px-3 max-md:pt-2 max-md:[&_button]:min-h-9 max-md:[&_.sg-seg>button]:px-2",
        compact ? "px-5 py-2" : "px-5 pt-4 pb-2 md:px-7",
      )}
    >
      <div className="flex flex-wrap items-center justify-end gap-2">
        {leading && <div className="mr-auto flex max-w-full overflow-x-auto max-md:min-w-0">{leading}</div>}
        <div
          className={cn(
            "flex h-9 max-md:h-10 max-md:flex-1 min-w-[min(100%,9rem)] items-center gap-2 rounded-full bg-muted/70 pr-1.5 pl-3 text-muted-foreground focus-within:ring-2 focus-within:ring-ring/60",
            compact ? "flex-1" : "w-56 sm:w-64",
          )}
        >
          <Search aria-hidden className="size-4 shrink-0" />
          <input
            ref={input}
            type="search"
            className="min-w-0 flex-1 bg-transparent text-sm max-md:text-base text-foreground outline-none placeholder:text-muted-foreground [&::-webkit-search-cancel-button]:hidden"
            aria-label={label}
            placeholder={placeholder}
            value={query}
            onChange={(e) => search(e.target.value)}
          />
          {query && (
            <Button
              size="icon-xs"
              variant="ghost"
              className="rounded-full"
              aria-label={t("studio_lobby_clear_search")}
              onClick={() => {
                search("");
                input.current?.focus();
              }}
            >
              <X />
            </Button>
          )}
        </div>
        {actions}
      </div>
      {!compact && children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </header>
  );
}
