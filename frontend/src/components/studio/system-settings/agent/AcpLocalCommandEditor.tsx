import { CheckCircle, Plus, RefreshCw, ShieldAlert, Terminal, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { AgentActivitySkeleton } from "@/components/studio/shared/StudioSkeleton";
import { Input } from "@/components/ui/input";
import type { AcpRegistryEntry } from "@/types/agent/agent-connection";
import { reportNonAbortError } from "@/utils/async";

export const ACP_CUSTOM_PRESET_ID = "acp-custom";

interface Props {
  selectedEntry?: AcpRegistryEntry;
  cliPath: string;
  cliArgs: string[];
  onChangeCliPath: (value: string) => void;
  onChangeCliArgs: (next: string[]) => void;
}

export function AcpLocalCommandEditor({
  selectedEntry,
  cliPath,
  cliArgs,
  onChangeCliPath,
  onChangeCliArgs,
}: Props) {
  const { t } = useTranslation(["dashboard", "common"]);
  const addArg = () => onChangeCliArgs([...cliArgs, ""]);
  const updateArg = (index: number, value: string) => {
    const next = [...cliArgs];
    next[index] = value;
    onChangeCliArgs(next);
  };
  const removeArg = (index: number) => onChangeCliArgs(cliArgs.filter((_, i) => i !== index));

  return (
    <div className="flex flex-col gap-4">
      {selectedEntry && (
        <div className="flex flex-col gap-2 rounded-md border border-border bg-card p-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{selectedEntry.display_name}</span>
            {selectedEntry.version && <Badge variant="secondary">v{selectedEntry.version}</Badge>}
            <Badge variant="outline">
              {selectedEntry.allow_silent_auto_update
                ? t("dashboard:acp_policy_verified")
                : t("dashboard:acp_policy_manual")}
            </Badge>
          </div>
          <p className="text-muted-foreground">{selectedEntry.description}</p>
          {selectedEntry.requires_explicit_confirmation && (
            <div className="flex flex-col gap-2 rounded-md border border-warn/40 bg-warn/10 p-2.5 text-foreground">
              <div className="flex items-start gap-2">
                <ShieldAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-warn" />
                <span>{t("dashboard:acp_unverified_warning")}</span>
              </div>
              {selectedEntry.install_hint && (
                <code className="pl-6 wrap-anywhere" translate="no">{selectedEntry.install_hint}</code>
              )}
            </div>
          )}
        </div>
      )}

      <div className="flex flex-col gap-1.5">
        <label htmlFor="acp-cli-command" className="text-sm font-medium">
          {t("dashboard:acp_command_label")}
        </label>
        <Input
          id="acp-cli-command"
          mono
          spellCheck={false}
          value={cliPath}
          onChange={(e) => onChangeCliPath(e.target.value)}
          placeholder="/usr/local/bin/my-acp-agent"
          data-testid="acp-command-input"
        />
        <p className="text-xs text-muted-foreground">{t("dashboard:acp_command_hint")}</p>
      </div>

      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium">{t("dashboard:acp_args_label")}</span>
          <Button type="button" size="xs" variant="outline" onClick={addArg} data-testid="acp-add-arg">
            <Plus aria-hidden data-icon="inline-start" />
            {t("dashboard:acp_add_arg")}
          </Button>
        </div>
        {cliArgs.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t("dashboard:acp_args_empty_hint")}</p>
        ) : (
          <div className="flex flex-col gap-2">
            {cliArgs.map((arg, index) => (
              <div key={`acp-arg-${index}`} className="flex items-center gap-2">
                <Input
                  mono
                  spellCheck={false}
                  value={arg}
                  onChange={(e) => updateArg(index, e.target.value)}
                  placeholder={`arg[${index}]`}
                  aria-label={t("dashboard:acp_arg_item_label", { index: index + 1 })}
                  data-testid={`acp-arg-input-${index}`}
                  className="flex-1"
                />
                <Button
                  type="button"
                  size="icon-sm"
                  variant="ghost"
                  onClick={() => removeArg(index)}
                  aria-label={t("dashboard:acp_remove_arg", { index: index + 1 })}
                  data-testid={`acp-remove-arg-${index}`}
                >
                  <Trash2 aria-hidden />
                </Button>
              </div>
            ))}
          </div>
        )}
        <p className="text-xs text-muted-foreground">{t("dashboard:acp_args_literal_hint")}</p>
      </div>
    </div>
  );
}

function useAcpRegistry() {
  const [entries, setEntries] = useState<AcpRegistryEntry[]>([]);
  const [loadingRegistry, setLoadingRegistry] = useState(true);
  const activeController = useRef<AbortController | null>(null);

  const loadEntries = useCallback((refresh: boolean) => {
    activeController.current?.abort();
    const controller = new AbortController();
    activeController.current = controller;
    API.listAcpRegistry({ signal: controller.signal, refresh })
      .then((res) => {
        if (!controller.signal.aborted) {
          setEntries(
            (res.entries ?? []).filter(
              (entry) => entry.entry_id !== "antigravity" && entry.entry_id !== "antigravity-acp",
            ),
          );
        }
      })
      .catch((err: unknown) => {
        reportNonAbortError("acp:list-registry", err, controller.signal);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingRegistry(false);
      });
  }, []);

  useEffect(() => {
    loadEntries(false);
    return () => activeController.current?.abort();
  }, [loadEntries]);

  const refreshRegistry = useCallback(() => {
    setLoadingRegistry(true);
    loadEntries(true);
  }, [loadEntries]);

  return {
    entries,
    loadingRegistry,
    refreshRegistry,
  };
}

export function AcpPresetPicker({ onSelect }: {
  onSelect: (entry: AcpRegistryEntry | null) => void;
}) {
  const { entries, loadingRegistry, refreshRegistry } = useAcpRegistry();
  const { t } = useTranslation("dashboard");
  const [query, setQuery] = useState("");
  const normalizedQuery = query.trim().toLowerCase();
  const visibleEntries = normalizedQuery
    ? entries.filter(
        (entry) =>
          entry.display_name.toLowerCase().includes(normalizedQuery) ||
          entry.entry_id.toLowerCase().includes(normalizedQuery) ||
          entry.description.toLowerCase().includes(normalizedQuery),
      )
    : entries;

  return (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-medium">{t("dashboard:acp_registry_title")}</span>
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          disabled={loadingRegistry}
          onClick={refreshRegistry}
          aria-label={t("dashboard:agent_cli_refresh")}
          data-testid="acp-registry-refresh"
        >
          {loadingRegistry ? <AgentActivitySkeleton /> : <RefreshCw aria-hidden />}
        </Button>
      </div>
      {(entries.length > 6 || query.length > 0) && (
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t("dashboard:acp_registry_title")}
          data-testid="acp-registry-filter"
          className="h-7 text-xs"
        />
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="xs"
          variant="outline"
          data-testid="acp-source-custom"
          onClick={() => onSelect(null)}
        >
          <Terminal aria-hidden data-icon="inline-start" />
          {t("dashboard:acp_custom_command_option")}
        </Button>
        {visibleEntries.map((entry) => (
          <Button
            key={entry.entry_id}
            type="button"
            size="xs"
            variant="outline"
            data-testid={`acp-registry-entry-${entry.entry_id}`}
            onClick={() => onSelect(entry)}
          >
            <span>{entry.display_name}</span>
            {entry.installed && <CheckCircle aria-hidden className="size-3 text-good" />}
          </Button>
        ))}
      </div>
    </>
  );
}
