import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useLocation } from "wouter";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Eraser, Link2, Loader2, MoreHorizontal, RefreshCw, Trash2 } from "lucide-react";

import { API } from "@/api";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { UnsavedChangesBar } from "@/components/shared/edit-unit/UnsavedChangesBar";
import { useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { DetailPane } from "@/components/shared/master-detail/DetailPane";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Textarea } from "@/components/ui/textarea";
import type { AgentMemoryScope } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";
import { formatShortDateTime } from "@/utils/date-format";

import {
  INDEX_LINE_LIMIT,
  memoryFilePath,
  resolveWikiLinkTarget,
  type MemoryEntry,
  type SelectedMemoryEntry,
} from "./memory-files";

export type MemoryEditorLayout = "pane" | "flow";

interface MemoryFileEditorProps {
  scope: AgentMemoryScope;
  entry: SelectedMemoryEntry;
  entries: MemoryEntry[];
  hrefFor: (file: string) => string;
  dir: string;
  layout: MemoryEditorLayout;
  onSaved: () => void;
  onRebuildIndex: () => void;
  onDelete: () => void;
  onClear: () => void;
}

export function MemoryFileEditor({
  scope,
  entry,
  entries,
  hrefFor,
  dir,
  layout,
  onSaved,
  onRebuildIndex,
  onDelete,
  onClear,
}: MemoryFileEditorProps) {
  const { t } = useTranslation("dashboard");
  const [content, setContent] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const filename = entry.name;

  // react-doctor-disable-next-line react-doctor/no-set-state-after-await-in-effect -- 每轮加载持有自己的 AbortController，await 之后两处写 state 前都先复核 signal.aborted，过期结果不会回写
  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      try {
        const raw = await API.getAgentMemoryFile(scope, filename, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setContent(raw);
      } catch (err) {
        if (controller.signal.aborted) return;
        setLoadError(errMsg(err));
      }
    };
    void load();
    return () => controller.abort();
  }, [attempt, filename, scope]);

  const header = (
    <EditorHeader
      entry={entry}
      entries={entries}
      hrefFor={hrefFor}
      path={memoryFilePath(dir, filename)}
      heading={layout === "pane" ? "h2" : "h3"}
      onRebuildIndex={onRebuildIndex}
      onDelete={onDelete}
      onClear={onClear}
    />
  );

  const inset = layout === "pane" ? "px-6 py-4" : "";
  let body: ReactNode;
  if (loadError !== null) {
    body = (
      <div role="alert" className={cn("flex flex-col items-start gap-3", inset)}>
        <p className="text-sm text-destructive">{t("agent_memory_load_failed", { message: loadError })}</p>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setLoadError(null);
            setAttempt((n) => n + 1);
          }}
        >
          {t("common:retry")}
        </Button>
      </div>
    );
  } else if (content === null) {
    body = (
      <p className={cn("flex items-center gap-2 text-sm text-muted-foreground", inset)}>
        <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
        {t("common:loading")}
      </p>
    );
  } else {
    return (
      <LoadedMemoryEditor
        scope={scope}
        entry={entry}
        entries={entries}
        hrefFor={hrefFor}
        dir={dir}
        content={content}
        layout={layout}
        onSaved={onSaved}
        onRebuildIndex={onRebuildIndex}
        onDelete={onDelete}
        onClear={onClear}
      />
    );
  }

  if (layout === "pane") return <DetailPane header={header}>{body}</DetailPane>;
  return (
    <section className="flex min-w-0 flex-col gap-4">
      {header}
      {body}
    </section>
  );
}

function EditorHeader({
  entry,
  entries,
  hrefFor,
  path,
  heading: Heading,
  saving = false,
  onRebuildIndex,
  onDelete,
  onClear,
}: {
  entry: SelectedMemoryEntry;
  entries: MemoryEntry[];
  hrefFor: (file: string) => string;
  path: string;
  heading: "h2" | "h3";
  saving?: boolean;
  onRebuildIndex: () => void;
  onDelete: () => void;
  onClear: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const confirmLeave = useConfirmLeave();
  const meta =
    entry.kind === "index"
      ? entry.overLimit
        ? t("agent_memory_index_over_limit", { count: entry.lineCount, limit: INDEX_LINE_LIMIT })
        : t("agent_memory_index_stats", { count: entry.lineCount, limit: INDEX_LINE_LIMIT })
      : entry.kind === "log"
        ? t("agent_memory_log_stats", { count: entry.lineCount })
        : entry.kind === "topic"
          ? t("agent_memory_modified_at", { time: formatShortDateTime(entry.modifiedAt) ?? "" })
          : null;

  return (
    <div className="flex items-start gap-3">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex min-w-0 items-center gap-2">
          <Heading className="flex min-w-0 font-mono text-base font-medium">
            <TruncatedText text={entry.name} />
          </Heading>
          {entry.kind === "topic" && entry.type !== null && (
            <Badge variant="secondary">{t(`agent_memory_type_${entry.type}`)}</Badge>
          )}
          {entry.kind === "log" && <Badge variant="secondary">{t("agent_memory_log_badge")}</Badge>}
        </div>
        {meta && (
          <p
            className={
              entry.kind === "index" && entry.overLimit ? "text-xs text-destructive" : "text-xs text-muted-foreground"
            }
          >
            {meta}
          </p>
        )}
        <TruncatedText text={path} className="font-mono text-xs text-muted-foreground" />
        {entry.kind === "topic" && entry.links.length > 0 && (
          <div className="mt-1 flex flex-wrap items-center gap-1.5" aria-label={t("agent_memory_wiki_links")}>
            <Link2 aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />
            {entry.links.map((target) => {
              const resolved = resolveWikiLinkTarget(target, entries);
              return resolved ? (
                <Button
                  key={target}
                  type="button"
                  variant="outline"
                  size="xs"
                  className="min-w-0 max-w-full shrink"
                  onClick={() => confirmLeave(() => navigate(hrefFor(resolved), { replace: true }))}
                >
                  <TruncatedText text={`[[${target}]]`} focusable={false} />
                </Button>
              ) : (
                <Badge key={target} variant="outline" className="min-w-0 max-w-full shrink">
                  <TruncatedText text={`[[${target}]]`} />
                </Badge>
              );
            })}
          </div>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button variant="outline" size="sm" disabled={saving} onClick={onDelete}>
          <Trash2 aria-hidden data-icon="inline-start" />
          {t("common:delete")}
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger
            disabled={saving}
            render={<Button variant="ghost" size="icon-sm" aria-label={t("agent_memory_more_actions")} />}
          >
            <MoreHorizontal aria-hidden />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem disabled={saving} onClick={onRebuildIndex}>
              <RefreshCw aria-hidden />
              {t("agent_memory_rebuild_index")}
            </DropdownMenuItem>
            <DropdownMenuItem variant="destructive" disabled={saving} onClick={onClear}>
              <Eraser aria-hidden />
              {t("agent_memory_clear_all")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </div>
  );
}

function LoadedMemoryEditor({
  scope,
  entry,
  entries,
  hrefFor,
  dir,
  content,
  layout,
  onSaved,
  onRebuildIndex,
  onDelete,
  onClear,
}: MemoryFileEditorProps & {
  content: string;
}) {
  const filename = entry.name;
  const { t } = useTranslation("dashboard");
  const save = useCallback(
    async (value: string) => {
      await API.saveAgentMemoryFile(scope, filename, value);
      onSaved();
    },
    [scope, filename, onSaved],
  );
  const unit = useEditUnit({
    source: content,
    save,
    leaveTitle: t("agent_memory_leave_title", { name: filename }),
  });

  const editor = (
    <Textarea
      mono
      value={unit.value}
      aria-label={filename}
      spellCheck={false}
      onChange={(event) => unit.setValue(event.target.value)}
      className={layout === "pane" ? "max-h-none min-h-40 flex-1" : "max-h-[50cqh] min-h-48"}
    />
  );

  const body = (
    <div className={cn("flex flex-col gap-3", layout === "pane" && "h-full min-h-72 max-w-252 px-6 py-4")}>
      <div className="flex min-h-0 flex-1 flex-col">{editor}</div>
      <UnsavedChangesBar unit={unit} className="shrink-0" />
    </div>
  );
  const header = (
    <EditorHeader
      entry={entry}
      entries={entries}
      hrefFor={hrefFor}
      path={memoryFilePath(dir, filename)}
      heading={layout === "pane" ? "h2" : "h3"}
      saving={unit.status === "saving"}
      onRebuildIndex={onRebuildIndex}
      onDelete={onDelete}
      onClear={onClear}
    />
  );
  if (layout === "pane") return <DetailPane header={header}>{body}</DetailPane>;
  return (
    <section className="flex min-w-0 flex-col gap-4">
      {header}
      {body}
    </section>
  );
}
