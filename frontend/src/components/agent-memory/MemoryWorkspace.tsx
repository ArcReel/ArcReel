import { MEMORY_FILE_PARAM } from "@/app-routes";
import { useCallback, useMemo, useState } from "react";
import { useLocation, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { FileText, History, ListTree, Loader2, Plus } from "lucide-react";

import { API } from "@/api";
import { DetailPane } from "@/components/shared/master-detail/DetailPane";
import type { SecondaryRailGroup } from "@/components/shared/master-detail/SecondaryRail";
import { Button } from "@/components/ui/button";
import { useAgentMemory, type AgentMemoryState } from "@/hooks/useAgentMemory";
import { useAppStore } from "@/stores/app-store";
import type { AgentMemoryScope } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

import { MemoryConfirmDialog, type MemoryConfirmRequest } from "./MemoryConfirmDialog";
import { MemoryCreateForm } from "./MemoryCreateForm";
import { MemoryFileEditor, type MemoryEditorLayout } from "./MemoryFileEditor";
import {
  INDEX_LINE_LIMIT,
  NEW_MEMORY_FILE,
  isIndexFilename,
  memoryEntries,
  resolveSelection,
  type MemoryEntry,
  type MemorySelection,
} from "./memory-files";

export interface MemoryWorkspace extends AgentMemoryState {
  entries: MemoryEntry[];
  selection: MemorySelection;
  group: SecondaryRailGroup;
  activeId: string;
  hrefFor: (file: string) => string;
  revision: number;
  bumpRevision: () => void;
}

export function useMemoryWorkspace(scope: AgentMemoryScope, hrefFor: (file: string) => string): MemoryWorkspace {
  const { t } = useTranslation("dashboard");
  const memory = useAgentMemory(scope);
  const search = useSearch();
  const [revision, setRevision] = useState(0);
  const bumpRevision = useCallback(() => setRevision((value) => value + 1), []);
  const entries = useMemo(() => memoryEntries(memory.overview), [memory.overview]);
  const selection = resolveSelection(new URLSearchParams(search).get(MEMORY_FILE_PARAM), entries);

  const group = useMemo<SecondaryRailGroup>(
    () => ({
      id: "files",
      label: t("agent_memory_files"),
      items: entries.map((entry) => ({
        id: entry.name,
        label: entry.name,
        description:
          entry.kind === "index"
            ? t(entry.overLimit ? "agent_memory_index_over_limit" : "agent_memory_index_stats", {
                count: entry.lineCount,
                limit: INDEX_LINE_LIMIT,
              })
            : entry.kind === "log"
              ? t("agent_memory_log_stats", { count: entry.lineCount })
              : (entry.description ?? t("agent_memory_no_description")),
        icon:
          entry.kind === "index" ? (
            <ListTree className="size-4" />
          ) : entry.kind === "log" ? (
            <History className="size-4" />
          ) : (
            <FileText className="size-4" />
          ),
        href: hrefFor(entry.name),
      })),
      action: {
        id: NEW_MEMORY_FILE,
        label: t("agent_memory_new_file"),
        icon: <Plus className="size-4" />,
        href: hrefFor(NEW_MEMORY_FILE),
      },
    }),
    [entries, hrefFor, t],
  );

  return {
    ...memory,
    entries,
    selection,
    group,
    activeId: selection.kind === "file" ? selection.entry.name : NEW_MEMORY_FILE,
    hrefFor,
    revision,
    bumpRevision,
  };
}

export function MemoryLoadState({ workspace, className }: { workspace: MemoryWorkspace; className?: string }) {
  const { t } = useTranslation("dashboard");
  if (workspace.error !== null) {
    return (
      <div role="alert" className={className}>
        <div className="flex flex-col items-start gap-3">
          <p className="text-sm text-destructive">{t("agent_memory_load_failed", { message: workspace.error })}</p>
          <Button variant="outline" size="sm" onClick={() => void workspace.reload()}>
            {t("common:retry")}
          </Button>
        </div>
      </div>
    );
  }
  if (workspace.overview === null) {
    return (
      <p className={className}>
        <span className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
          {t("common:loading")}
        </span>
      </p>
    );
  }
  return null;
}

export function MemoryDetail({ workspace, layout }: { workspace: MemoryWorkspace; layout: MemoryEditorLayout }) {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const [confirm, setConfirm] = useState<MemoryConfirmRequest | null>(null);
  const { scope, reload, forget, entries, selection, hrefFor, bumpRevision } = workspace;
  const dir = workspace.overview?.path ?? "";

  const onSaved = useCallback(() => {
    void reload();
    bumpRevision();
  }, [bumpRevision, reload]);

  const onRebuildIndex = useCallback(async () => {
    try {
      const result = await API.rebuildAgentMemoryIndex(scope);
      bumpRevision();
      useAppStore.getState().pushToast(t("agent_memory_rebuild_success", { count: result.indexed_files }), "success");
    } catch (err) {
      useAppStore.getState().pushToast(t("agent_memory_action_failed", { message: errMsg(err) }), "error");
    }
  }, [bumpRevision, scope, t]);

  const requestDelete = (name: string) =>
    setConfirm({
      title: t("agent_memory_delete_confirm_title", { name }),
      description: t(
        isIndexFilename(name)
          ? scope.level === "user"
            ? "agent_memory_delete_index_confirm_desc"
            : "agent_memory_delete_index_project_confirm_desc"
          : scope.level === "user"
            ? "agent_memory_delete_confirm_desc"
            : "agent_memory_delete_project_confirm_desc",
      ),
      confirmLabel: scope.level === "user" ? t("common:delete") : t("file_view_move_to_trash"),
      run: async () => {
        await API.deleteAgentMemoryFile(scope, name);
        forget(name);
        navigate(hrefFor(""), { replace: true });
        await reload();
        bumpRevision();
      },
    });

  const requestClear = () =>
    setConfirm({
      title:
        scope.level === "user"
          ? t("agent_memory_clear_user_confirm_title")
          : t("agent_memory_clear_project_confirm_title"),
      description: t(
        scope.level === "user" ? "agent_memory_clear_confirm_desc" : "agent_memory_clear_project_confirm_desc",
        { count: entries.length },
      ),
      confirmLabel: t("agent_memory_clear"),
      run: async () => {
        await API.clearAgentMemory(scope);
        forget();
        navigate(hrefFor(""), { replace: true });
        await reload();
        bumpRevision();
      },
    });

  const heading = layout === "pane" ? "h2" : "h3";
  let detail;
  if (selection.kind === "file") {
    detail = (
      <MemoryFileEditor
        key={selection.entry.name}
        scope={scope}
        entry={selection.entry}
        entries={entries}
        hrefFor={hrefFor}
        dir={dir}
        layout={layout}
        onSaved={onSaved}
        onRebuildIndex={() => void onRebuildIndex()}
        onDelete={() => requestDelete(selection.entry.name)}
        onClear={requestClear}
      />
    );
  } else {
    const form = (
      <MemoryCreateForm
        scope={scope}
        entries={entries}
        empty={selection.empty}
        intro={layout === "pane" ? t("agent_memory_user_desc") : undefined}
        heading={heading}
        onCreated={async (name, signal) => {
          await reload();
          bumpRevision();
          if (!signal.aborted) navigate(hrefFor(name), { replace: true });
        }}
      />
    );
    detail =
      layout === "pane" ? (
        <DetailPane>
          <div className="px-6 py-6">{form}</div>
        </DetailPane>
      ) : (
        form
      );
  }

  return (
    <>
      {detail}
      <MemoryConfirmDialog request={confirm} onClose={() => setConfirm(null)} />
    </>
  );
}
