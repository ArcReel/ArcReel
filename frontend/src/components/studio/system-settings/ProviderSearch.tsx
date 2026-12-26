import { useRef } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useIsMobile } from "@/hooks/useIsMobile";

export function ProviderSearch({ label, query, setQuery, className }: {
  label: string;
  query: string;
  setQuery: (query: string) => void;
  className: string;
}) {
  const { t } = useTranslation("dashboard");
  const input = useRef<HTMLInputElement>(null);
  const mobile = useIsMobile();
  const search = (
    <Input ref={input} type="search" aria-label={label} placeholder={label}
      className={mobile ? "h-[40px] pr-[40px] [&::-webkit-search-cancel-button]:hidden" : className}
      value={query} onChange={(e) => setQuery(e.target.value)} />
  );
  if (!mobile) return search;
  return (
    <div className={`relative ${className}`}>
      {search}
      {query && <Button variant="ghost" size="icon" className="absolute top-0 right-0 size-[40px]"
        aria-label={t("studio_lobby_clear_search")} onClick={() => {
          setQuery("");
          input.current?.focus();
        }}>
        <X aria-hidden />
      </Button>}
    </div>
  );
}
