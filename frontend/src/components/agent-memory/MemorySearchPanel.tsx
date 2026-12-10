import { useEffect, useId, useRef, useState } from "react";
import { useLocation } from "wouter";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Loader2, Search, X } from "lucide-react";

import { API } from "@/api";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Badge } from "@/components/ui/badge";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group";
import type { AgentMemorySearchHit } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

import type { MemoryEditorLayout } from "./MemoryFileEditor";
import type { MemoryWorkspace } from "./MemoryWorkspace";

export function MemorySearchPanel({ workspace, layout }: { workspace: MemoryWorkspace; layout: MemoryEditorLayout }) {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const confirmLeave = useConfirmLeave();
  const inputId = useId();
  const { scope, hrefFor, revision } = workspace;
  const scopeKey = scope.level === "user" ? "user" : `project:${scope.projectName}`;

  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<AgentMemorySearchHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const genRef = useRef(0);

  const trimmed = query.trim();

  useEffect(() => {
    genRef.current += 1;
    abortRef.current?.abort();
    if (!trimmed) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- 清空检索词时同步重置受控结果状态
      setHits(null);
      setError(null);
      setSearching(false);
      return;
    }

    const gen = genRef.current;
    const controller = new AbortController();
    abortRef.current = controller;
    setSearching(true);
    setError(null);

    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          const response = await API.searchAgentMemory(scope, trimmed, {
            limit: 20,
            signal: controller.signal,
          });
          if (controller.signal.aborted || genRef.current !== gen) return;
          setHits(response.hits);
        } catch (err) {
          if (controller.signal.aborted || genRef.current !== gen) return;
          setError(errMsg(err));
          setHits(null);
        } finally {
          if (!controller.signal.aborted && genRef.current === gen) {
            setSearching(false);
          }
        }
      })();
    }, 180);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [revision, scope, scopeKey, trimmed]);

  const openHit = (filename: string) => {
    confirmLeave(() => {
      navigate(hrefFor(filename), { replace: true });
      if (!workspace.entries.some((entry) => entry.name === filename)) void workspace.reload();
    });
  };

  return (
    <div
      className={cn(
        "flex shrink-0 flex-col gap-2",
        layout === "pane" ? "border-b border-border px-6 py-2.5" : "border-b border-border pb-3",
      )}
    >
      <div className="flex items-center gap-2">
        <InputGroup className="max-w-96 flex-1">
          <InputGroupAddon align="inline-start">
            {searching ? <Loader2 aria-hidden className="size-3.5 animate-spin" /> : <Search aria-hidden className="size-3.5" />}
          </InputGroupAddon>
          <InputGroupInput
            id={inputId}
            type="text"
            role="searchbox"
            value={query}
            aria-label={t("agent_memory_search_label")}
            placeholder={t("agent_memory_search_placeholder")}
            onChange={(event) => setQuery(event.target.value)}
          />
          {query !== "" && (
            <InputGroupAddon align="inline-end">
              <InputGroupButton
                aria-label={t("agent_memory_search_clear")}
                onClick={() => setQuery("")}
              >
                <X aria-hidden className="size-3.5" />
              </InputGroupButton>
            </InputGroupAddon>
          )}
        </InputGroup>
        {trimmed !== "" && hits !== null && !searching && (
          <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
            {t("agent_memory_search_count", { count: hits.length })}
          </span>
        )}
      </div>

      {error !== null && (
        <p role="alert" className="text-xs text-destructive">
          {t("agent_memory_search_failed", { message: error })}
        </p>
      )}

      {trimmed !== "" && hits !== null && (
        <div
          role="region"
          aria-label={t("agent_memory_search_results")}
          className="relative max-h-48 overflow-y-auto rounded-md border border-border bg-card/60"
        >
          {hits.length === 0 ? (
            <p className="px-3 py-2 text-xs text-muted-foreground">{t("agent_memory_search_empty")}</p>
          ) : (
            <ul className="divide-y divide-border">
              {hits.map((hit) => (
                <li key={hit.filename}>
                  <button
                    type="button"
                    className="flex w-full flex-col items-start gap-1 px-3 py-2 text-left transition-colors outline-none hover:bg-muted/50 focus-visible:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring/50"
                    onClick={() => openHit(hit.filename)}
                  >
                    <div className="flex w-full min-w-0 items-center gap-2">
                      <span className="min-w-0 flex-1 font-mono text-xs font-medium text-foreground">
                        <TruncatedText text={hit.filename} focusable={false} />
                      </span>
                      {hit.memory_type && (
                        <Badge variant="secondary">{t(`agent_memory_type_${hit.memory_type}`)}</Badge>
                      )}
                      <span className="shrink-0 font-mono text-xs text-muted-foreground tabular-nums">
                        L{hit.line}
                      </span>
                    </div>
                    {hit.snippet && (
                      <p className="line-clamp-2 w-full text-xs wrap-break-word text-muted-foreground">
                        {hit.snippet}
                      </p>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
