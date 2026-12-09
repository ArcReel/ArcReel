import { useEffect, useState } from "react";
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

function DiscoveredServerRow({
  item,
  checked,
  disabled,
  onToggle,
}: {
  item: DiscoveredMcpServer;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const detailText = item.transport === "http" ? (item.url ?? "") : [item.command ?? "", ...item.args].join(" ");
  return (
    <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3 hover:bg-muted/30">
      <Checkbox checked={checked} onCheckedChange={onToggle} disabled={disabled} className="mt-0.5" />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{item.name}</span>
          <Badge variant="outline">{sourceCliLabel(item.source_cli)}</Badge>
          <Badge variant="secondary">{item.transport}</Badge>
          {item.already_configured && <Badge variant="outline">{t("mcp_import_already_exists")}</Badge>}
        </div>
        <TruncatedText text={detailText} className="text-xs text-muted-foreground" />
        {item.stripped_secret_keys.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-warn">
            <AlertTriangle aria-hidden className="size-3.5 shrink-0" />
            <span>{t("mcp_import_stripped_secrets", { keys: item.stripped_secret_keys.join(", ") })}</span>
          </div>
        )}
      </div>
    </label>
  );
}

function DiscoveredServerList({
  loading,
  items,
  selected,
  disabled,
  onToggle,
}: {
  loading: boolean;
  items: DiscoveredMcpServer[];
  selected: Set<string>;
  disabled: boolean;
  onToggle: (key: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  if (loading) {
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
        <Loader2 aria-hidden className="size-4 animate-spin" />
        {t("mcp_import_scanning")}
      </div>
    );
  }
  if (items.length === 0) {
    return <p className="py-6 text-sm text-muted-foreground">{t("mcp_import_empty")}</p>;
  }
  return (
    <div className="flex flex-col gap-2.5">
      {items.map((item) => {
        const key = candidateKey(item);
        return (
          <DiscoveredServerRow
            key={key}
            item={item}
            checked={selected.has(key)}
            disabled={disabled}
            onToggle={() => onToggle(key)}
          />
        );
      })}
    </div>
  );
}

function McpImportDialogContent({
  scope,
  scopeId,
  onImported,
  refreshError,
  importing,
  setImporting,
  onClose,
}: Omit<McpImportDialogProps, "open" | "onOpenChange"> & {
  importing: boolean;
  setImporting: (next: boolean) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [discovery, setDiscovery] = useState<{
    items: DiscoveredMcpServer[];
    error: string | null;
  } | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [importError, setImportError] = useState<string | null>(null);
  const [importedCount, setImportedCount] = useState<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    API.discoverLocalMcpServers({ scope, scope_id: scopeId }, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        const list = res.discovered ?? [];
        setDiscovery({ items: list, error: null });
        setSelected(new Set(list.filter((i) => !i.already_configured).map(candidateKey)));
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setDiscovery({ items: [], error: errMsg(err) });
      });
    return () => controller.abort();
  }, [scope, scopeId]);

  const loading = discovery === null;
  const items = discovery?.items ?? [];
  const alertMessage = importError ?? discovery?.error ?? (importedCount !== null ? refreshError : null);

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
    setImportError(null);
    try {
      let count = importedCount;
      if (count === null) {
        const res = await API.importLocalMcpServers({ scope, scope_id: scopeId, items: chosen });
        count = res.imported.length;
        setImportedCount(count);
      }
      if (!(await onImported())) return;
      useAppStore.getState().pushToast(t("dashboard:mcp_import_done", { count }), "success");
      onClose();
    } catch (err) {
      setImportError(errMsg(err));
    } finally {
      setImporting(false);
    }
  };

  return (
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

          {alertMessage && (
            <p role="alert" className="text-sm text-destructive">
              {alertMessage}
            </p>
          )}

          <DiscoveredServerList
            loading={loading}
            items={items}
            selected={selected}
            disabled={importing || importedCount !== null}
            onToggle={toggleItem}
          />
        </div>
      </DialogBody>
      <DialogFooter>
        <Button variant="outline" onClick={onClose} disabled={importing}>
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
  );
}

export function McpImportDialog({ open, onOpenChange, ...rest }: McpImportDialogProps) {
  const [importing, setImporting] = useState(false);

  return (
    <Dialog open={open} onOpenChange={(next) => !importing && onOpenChange(next)}>
      {open && (
        <McpImportDialogContent
          key={`${rest.scope}:${rest.scopeId}`}
          {...rest}
          importing={importing}
          setImporting={setImporting}
          onClose={() => onOpenChange(false)}
        />
      )}
    </Dialog>
  );
}
