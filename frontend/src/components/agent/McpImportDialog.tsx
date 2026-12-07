import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Download, Loader2, ShieldCheck } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import type { CliDiscoverySource, DiscoveredMcpServer, McpScope } from "@/types";
import { errMsg } from "@/utils/async";

interface McpImportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  scope: McpScope;
  scopeId: string;
  onImported: () => Promise<boolean>;
  refreshError: string | null;
}

function sourceCliLabel(source: CliDiscoverySource): string {
  switch (source) {
    case "claude_code":
      return "Claude Code";
    case "codex":
      return "Codex";
    case "antigravity":
      return "Antigravity";
  }
}

function candidateKey(item: Pick<DiscoveredMcpServer, "source_cli" | "name">): string {
  return `${item.source_cli}::${item.name}`;
}

export function McpImportDialog({
  open,
  onOpenChange,
  scope,
  scopeId,
  onImported,
  refreshError,
}: McpImportDialogProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [items, setItems] = useState<DiscoveredMcpServer[]>([]);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importedCount, setImportedCount] = useState<number | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  const discover = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const res = await API.discoverLocalMcpServers({ scope, scope_id: scopeId }, { signal: controller.signal });
      if (controller.signal.aborted) return;
      const list = res.discovered ?? [];
      setItems(list);
      setSelected(new Set(list.filter((i) => !i.already_configured).map(candidateKey)));
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(errMsg(err));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [scope, scopeId]);

  useEffect(() => {
    if (!open) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 打开导入弹窗时触发只读探测
    void discover();
    return () => controllerRef.current?.abort();
  }, [open, discover]);

  const toggleItem = (key: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const handleImport = async () => {
    const chosen = items
      .filter((item) => selected.has(candidateKey(item)))
      .map((item) => ({ source_cli: item.source_cli, name: item.name }));
    if (chosen.length === 0 && importedCount === null) return;

    setImporting(true);
    setError(null);
    try {
      let count = importedCount;
      if (count === null) {
        const res = await API.importLocalMcpServers({ scope, scope_id: scopeId, items: chosen });
        count = res.imported.length;
        setImportedCount(count);
      }
      if (!(await onImported())) return;
      useAppStore.getState().pushToast(t("dashboard:mcp_import_done", { count }), "success");
      onOpenChange(false);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setImporting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !importing && onOpenChange(next)}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>{t("dashboard:mcp_import_title")}</DialogTitle>
          <DialogDescription>{t("dashboard:mcp_import_desc")}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-4">
            <Alert>
              <ShieldCheck aria-hidden />
              <AlertDescription>{t("dashboard:mcp_import_readonly_notice")}</AlertDescription>
            </Alert>

            {(error || (importedCount !== null && refreshError)) && (
              <p role="alert" className="text-sm text-destructive">
                {error || refreshError}
              </p>
            )}

            {loading ? (
              <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
                <Loader2 aria-hidden className="size-4 animate-spin" />
                {t("dashboard:mcp_import_scanning")}
              </div>
            ) : items.length === 0 ? (
              <p className="py-6 text-sm text-muted-foreground">{t("dashboard:mcp_import_empty")}</p>
            ) : (
              <div className="flex flex-col gap-2.5">
                {items.map((item) => {
                  const key = candidateKey(item);
                  const checked = selected.has(key);
                  return (
                    <label
                      key={key}
                      className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3 hover:bg-muted/30"
                    >
                      <Checkbox
                        checked={checked}
                        onCheckedChange={() => toggleItem(key)}
                        disabled={importing || importedCount !== null}
                        className="mt-0.5"
                      />
                      <div className="flex min-w-0 flex-1 flex-col gap-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium">{item.name}</span>
                          <Badge variant="outline">{sourceCliLabel(item.source_cli)}</Badge>
                          <Badge variant="secondary">{item.transport}</Badge>
                          {item.already_configured && (
                            <Badge variant="outline">{t("dashboard:mcp_import_already_exists")}</Badge>
                          )}
                        </div>
                        <TruncatedText
                          text={
                            item.transport === "http" ? (item.url ?? "") : [item.command ?? "", ...item.args].join(" ")
                          }
                          className="text-xs text-muted-foreground"
                        />
                        {item.stripped_secret_keys.length > 0 && (
                          <div className="flex flex-wrap items-center gap-1.5 text-xs text-warn">
                            <AlertTriangle aria-hidden className="size-3.5 shrink-0" />
                            <span>
                              {t("dashboard:mcp_import_stripped_secrets", {
                                keys: item.stripped_secret_keys.join(", "),
                              })}
                            </span>
                          </div>
                        )}
                      </div>
                    </label>
                  );
                })}
              </div>
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={importing}>
            {t("common:cancel")}
          </Button>
          <Button
            onClick={() => void handleImport()}
            disabled={importing || (importedCount === null && selected.size === 0)}
          >
            {importing ? (
              <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
            ) : (
              <Download aria-hidden data-icon="inline-start" />
            )}
            {importedCount === null ? t("dashboard:mcp_import_confirm", { count: selected.size }) : t("common:retry")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
