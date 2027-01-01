import { FileRowsSkeleton } from "../../shared/StudioSkeleton";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronRight, Download, File, Folder, FolderOpen, Loader2, RefreshCw, Trash2, X } from "lucide-react";

import { API } from "@/api";
import { MobileSheet } from "@/components/studio/mobile/MobileSheet";
import { useIsMobile } from "@/hooks/useIsMobile";
import { useInspectorPresence } from "@/components/studio/shared/useInspectorPresence";
import { DetailPane } from "@/components/studio/shared/DetailPane";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAppStore } from "@/stores/app-store";
import type { FileViewEntry, FileViewOwner } from "@/types";
import { errMsg } from "@/utils/async";
import { formatShortDateTime } from "@/utils/date-format";
import { downloadBlob } from "@/utils/download";
import { formatFileSize } from "@/utils/file-size";
import { cn } from "cn";

import { FilePreview } from "./FilePreview";
import { TrashSection } from "./TrashSection";
import { canDeleteFile } from "../model/file-view-model";

type DirectoryState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; entries: FileViewEntry[] };

function useDirectories(projectName: string, refreshKey: number) {
  const [directories, setDirectories] = useState<ReadonlyMap<string, DirectoryState>>(new Map());
  const [checked, setChecked] = useState<ReadonlyMap<string, FileViewEntry>>(new Map());
  const controllersRef = useRef(new Map<string, AbortController>());

  useEffect(() => {
    const controllers = controllersRef.current;
    return () => {
      for (const controller of controllers.values()) controller.abort();
      controllers.clear();
    };
  }, []);

  const loadedRef = useRef(new Set<string>());

  const load = useCallback(
    (path: string) => {
      loadedRef.current.add(path);
      controllersRef.current.get(path)?.abort();
      const controller = new AbortController();
      controllersRef.current.set(path, controller);
      const { signal } = controller;
      const reconcileSelection = (entries: FileViewEntry[]) => {
        setChecked((current) => {
          if (!current.size) return current;
          const listed = new Map(entries.map((entry) => [entry.path, entry]));
          const next = new Map(current);
          for (const key of current.keys()) {
            if (parentPath(key) !== path) continue;
            const entry = listed.get(key);
            if (entry && canDeleteFile(entry)) next.set(key, entry);
            else next.delete(key);
          }
          return next;
        });
      };
      API.getFileView(projectName, path, { signal })
        .then((listing) => {
          if (signal.aborted) return;
          setDirectories((current) => new Map(current).set(path, { status: "ready", entries: listing.entries }));
          reconcileSelection(listing.entries);
        })
        .catch((error: unknown) => {
          if (signal.aborted) return;
          setDirectories((current) => new Map(current).set(path, { status: "error", message: errMsg(error) }));
          reconcileSelection([]);
        });
    },
    [projectName],
  );

  const trashRevision = useAppStore((s) => s.trashRevision);
  useEffect(() => {
    const paths = loadedRef.current.size > 0 ? [...loadedRef.current] : [""];
    for (const path of paths) load(path);
  }, [load, trashRevision, refreshKey]);

  const retry = useCallback(
    (path: string) => {
      setDirectories((current) => new Map(current).set(path, { status: "loading" }));
      load(path);
    },
    [load],
  );

  const dropEntry = useCallback((path: string) => {
    const parent = parentPath(path);
    controllersRef.current.get(parent)?.abort();
    setDirectories((current) => {
      const directory = current.get(parent);
      if (directory?.status !== "ready") return current;
      return new Map(current).set(parent, { status: "ready", entries: directory.entries.filter((entry) => entry.path !== path) });
    });
  }, []);

  return { directories, load, retry, dropEntry, checked, setChecked };
}

function parentPath(path: string): string {
  return path.slice(0, Math.max(path.lastIndexOf("/"), 0));
}

function findEntry(directories: ReadonlyMap<string, DirectoryState>, path: string): FileViewEntry | null {
  const directory = directories.get(parentPath(path));
  return directory?.status === "ready" ? (directory.entries.find((entry) => entry.path === path) ?? null) : null;
}

type FileViewSection = "files" | "trash";

export type OpenFileOwner = (owner: FileViewOwner) => (() => void) | null;

export function FileView({ projectName, openOwner }: { projectName: string; openOwner: OpenFileOwner }) {
  const { t } = useTranslation("dashboard");
  const [section, setSection] = useState<FileViewSection>("files");
  const [trashMounted, setTrashMounted] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  const id = useId();
  const tabId = (value: FileViewSection) => `${id}-${value}-tab`;
  const panelId = (value: FileViewSection) => `${id}-${value}-panel`;
  const panelProps = (value: FileViewSection) => ({
    id: panelId(value),
    role: "tabpanel",
    "aria-labelledby": tabId(value),
    hidden: section !== value,
    className: "flex min-h-0 flex-1 flex-col",
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border px-5 py-3">
        <h2 className="text-base font-semibold">{t("file_view_title")}</h2>
        <div className="flex flex-wrap items-center gap-2">
          <Tabs
            value={section}
            onValueChange={(value: FileViewSection) => {
              setSection(value);
              if (value === "trash") setTrashMounted(true);
            }}
          >
            <TabsList aria-label={t("file_view_sections_aria")}>
              <TabsTrigger value="files" id={tabId("files")} aria-controls={panelId("files")}>
                {t("file_view_section_files")}
              </TabsTrigger>
              <TabsTrigger value="trash" id={tabId("trash")} aria-controls={trashMounted ? panelId("trash") : undefined}>
                {t("file_view_section_trash")}
              </TabsTrigger>
            </TabsList>
          </Tabs>
          <Button variant="outline" size="sm" onClick={() => setRefreshKey((key) => key + 1)}>
            <RefreshCw data-icon="inline-start" aria-hidden />
            {t("file_view_refresh")}
          </Button>
        </div>
      </header>
      <div {...panelProps("files")}>
        <FilesSection active={section === "files"} projectName={projectName} refreshKey={refreshKey} openOwner={openOwner} />
      </div>
      {trashMounted ? (
        <div {...panelProps("trash")}>
          <TrashSection projectName={projectName} refreshKey={refreshKey} />
        </div>
      ) : null}
    </div>
  );
}

function FilesSection({
  active,
  projectName,
  refreshKey,
  openOwner,
}: {
  active: boolean;
  projectName: string;
  refreshKey: number;
  openOwner: OpenFileOwner;
}) {
  const { t } = useTranslation("dashboard");
  const mobile = useIsMobile();
  const { directories, load, retry, dropEntry, checked, setChecked } = useDirectories(projectName, refreshKey);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const selected = selectedPath === null ? null : findEntry(directories, selectedPath);
  const [deleting, setDeleting] = useState(false);

  const toggle = (path: string) => {
    const next = new Set(expanded);
    if (next.has(path)) next.delete(path);
    else {
      next.add(path);
      if (directories.get(path)?.status === "error") retry(path);
      else if (!directories.has(path)) load(path);
    }
    setExpanded(next);
  };

  const toggleChecked = (entry: FileViewEntry) => {
    setChecked((current) => {
      const next = new Map(current);
      if (next.has(entry.path)) next.delete(entry.path);
      else next.set(entry.path, entry);
      return next;
    });
  };

  const moveToTrash = async (entries: FileViewEntry[]) => {
    if (deleting) return;
    setDeleting(true);
    try {
      await Promise.all(entries.map(async (entry) => {
        try {
          const { record } = await API.deleteFileViewEntry(projectName, entry.path);
          dropEntry(entry.path);
          setSelectedPath((current) => (current === entry.path ? null : current));
          setChecked((current) => {
            const next = new Map(current);
            next.delete(entry.path);
            return next;
          });
          useAppStore.getState().pushToast(t("file_view_moved_to_trash", { name: entry.name }), "info", {
            action: {
              label: t("trash_restore"),
              onClick: () => {
                API.restoreTrashRecord(projectName, record.id)
                  .catch((error: unknown) => {
                    useAppStore.getState().pushToast(t("trash_action_failed", { message: errMsg(error) }), "error");
                  })
                  .finally(() => useAppStore.getState().invalidateTrash());
              },
            },
          });
        } catch (error) {
          useAppStore.getState().pushToast(t("file_view_delete_failed", { name: entry.name, message: errMsg(error) }), "error");
        }
      }));
    } finally {
      setDeleting(false);
      useAppStore.getState().invalidateTrash();
    }
  };

  const { shown, onOpenChangeComplete } = useInspectorPresence(mobile && active ? selected : null, mobile);
  const entry = mobile ? shown : selected;
  const detail = entry && (
    <FileDetail key={entry.path} projectName={projectName} entry={entry} deleting={deleting}
      onDelete={() => void moveToTrash([entry])} openOwner={openOwner} />
  );
  return (
    <div className="@container/files flex min-h-0 flex-1">
      <nav
        aria-label={t("file_view_tree_label")}
        className={cn("relative flex min-w-0 flex-col overflow-y-auto border-r px-2 py-3 [scrollbar-gutter:stable]",
          selected && !mobile ? "w-[clamp(160px,32cqw,360px)] shrink-0" : "flex-1")}
      >
        {checked.size > 0 ? (
          <div className="flex flex-wrap items-center gap-2 px-2 pb-3">
            <Button variant="outline" size="sm" disabled={deleting} onClick={() => void moveToTrash([...checked.values()])}>
              {deleting ? <Loader2 data-icon="inline-start" aria-hidden className="animate-spin" /> : <Trash2 data-icon="inline-start" aria-hidden />}
              {t("file_view_delete_selected", { total: checked.size })}
            </Button>
            <Button variant="ghost" size="sm" disabled={deleting} onClick={() => setChecked(new Map())}>
              {t("file_view_clear_selection")}
            </Button>
          </div>
        ) : null}
        <DirectoryList
          path=""
          directories={directories}
          expanded={expanded}
          selectedPath={selectedPath}
          onToggle={toggle}
          onSelect={(entry) => setSelectedPath(entry.path)}
          onRetry={retry}
          checked={checked}
          deleting={deleting}
          onCheck={toggleChecked}
        />
      </nav>
      {mobile ? (
        <MobileSheet onOpenChangeComplete={onOpenChangeComplete} side="bottom" height="tall" className="h-[88dvh]" scrollable
          aria-label={shown?.name ?? t("file_view_title")} open={active && !!selected}
          onOpenChange={open => { if (!open) setSelectedPath(null); }}>
          <Button variant="ghost" size="icon" className="absolute top-0 right-3 size-11"
            aria-label={t("common:close")} onClick={() => setSelectedPath(null)}><X /></Button>
          {detail}
        </MobileSheet>
      ) : detail ?? (
        <div className="hidden w-2/5 max-w-sm p-5 @xl/files:block">
          <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed bg-muted/30 px-4 py-10 text-center text-sm text-muted-foreground">
            <File aria-hidden className="size-6" />
            {t("file_view_select_hint")}
          </div>
        </div>
      )}
    </div>
  );
}

interface DirectoryListProps {
  path: string;
  directories: ReadonlyMap<string, DirectoryState>;
  expanded: ReadonlySet<string>;
  selectedPath: string | null;
  onToggle: (path: string) => void;
  onSelect: (entry: FileViewEntry) => void;
  onRetry: (path: string) => void;
  checked: ReadonlyMap<string, FileViewEntry>;
  deleting: boolean;
  onCheck: (entry: FileViewEntry) => void;
}

function DirectoryList(props: DirectoryListProps) {
  const { t } = useTranslation("dashboard");
  const { path, directories, expanded, selectedPath, onToggle, onSelect, onRetry, checked, deleting, onCheck } = props;
  const state = directories.get(path);
  if (!state || state.status === "loading") {
    return <FileRowsSkeleton />;
  }
  if (state.status === "error") {
    return (
      <div className="flex flex-col items-start gap-1 px-2 py-1 text-xs text-destructive">
        <p className="wrap-break-word">{t("file_view_dir_load_failed", { message: state.message })}</p>
        <Button variant="link" size="xs" onClick={() => onRetry(path)}>
          {t("file_view_retry")}
        </Button>
      </div>
    );
  }
  if (state.entries.length === 0) {
    return <p className="px-2 py-1 text-xs text-muted-foreground">{t("file_view_empty_dir")}</p>;
  }
  const isSystem = (entry: FileViewEntry) => path === "" && (entry.name.startsWith(".") || entry.role === "agent_config");
  const system = state.entries.filter(isSystem);
  const rows = (entries: FileViewEntry[]) => (
    <ul className="flex flex-col gap-px">
      {entries.map((entry) => {
        const open = expanded.has(entry.path);
        const rowClass = "focus-ring flex w-full min-w-0 max-md:min-h-11 items-center gap-1.5 rounded-md px-2 py-1 text-left text-sm transition-colors duration-fast";
        if (entry.type === "directory") {
          const Icon = open ? FolderOpen : Folder;
          return (
            <li key={entry.path}>
              <button
                type="button"
                aria-expanded={open}
                onClick={() => onToggle(entry.path)}
                className={cn(rowClass, "text-subtle-foreground hover:bg-muted/60 hover:text-foreground")}
              >
                <ChevronRight aria-hidden className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} />
                <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                <TruncatedText text={entry.name} focusable={false} className="flex-1" />
                <span className="num shrink-0 text-xs text-muted-foreground">{formatFileSize(entry.size)}</span>
              </button>
              {open ? (
                <div className="pl-4">
                  <DirectoryList {...props} path={entry.path} />
                </div>
              ) : null}
            </li>
          );
        }
        const active = entry.path === selectedPath;
        return (
          <li key={entry.path} className="flex min-w-0 items-center gap-1">
            {canDeleteFile(entry) ? (
              <Checkbox
                aria-label={t("file_view_select_file", { name: entry.name })}
                checked={checked.has(entry.path)}
                disabled={deleting}
                onCheckedChange={() => onCheck(entry)}
                className="ml-2"
              />
            ) : null}
            <button
              type="button"
              aria-pressed={active}
              onClick={() => onSelect(entry)}
              className={cn(
                rowClass,
                canDeleteFile(entry) ? "flex-1" : "pl-7",
                active ? "bg-primary/15 text-foreground" : "text-subtle-foreground hover:bg-muted/60 hover:text-foreground",
              )}
            >
              <File aria-hidden className="size-4 shrink-0 self-start mt-0.5 text-muted-foreground" />
              <span className="flex min-w-0 flex-1 flex-col">
                <TruncatedText text={entry.name} focusable={false} />
                <span className="text-xs text-muted-foreground">
                  {entry.role ? `${t(`file_view_role_${entry.role}`)} · ` : null}
                  <span className="num">{formatFileSize(entry.size)}</span>
                  {entry.remote_only ? ` · ${t("file_view_remote_only")}` : null}
                </span>
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
  if (!system.length) return rows(state.entries);
  return (
    <>
      {rows(state.entries.filter(entry => !isSystem(entry)))}
      <Collapsible className="mt-2 border-t pt-2">
        <CollapsibleTrigger className="focus-ring flex w-full items-center gap-1.5 rounded-md px-2 py-1 text-sm text-muted-foreground hover:bg-muted/60 aria-expanded:*:rotate-90">
          <ChevronRight aria-hidden className="size-3.5 transition-transform" />
          {t("file_view_system")}
        </CollapsibleTrigger>
        <CollapsibleContent className="pl-4">{rows(system)}</CollapsibleContent>
      </Collapsible>
    </>
  );
}

function FileDetail({
  projectName,
  entry,
  deleting,
  onDelete,
  openOwner,
}: {
  projectName: string;
  entry: FileViewEntry;
  deleting: boolean;
  onDelete: () => void;
  openOwner: OpenFileOwner;
}) {
  const { t } = useTranslation("dashboard");
  const [downloading, setDownloading] = useState(false);
  const openInHost = entry.owner && openOwner(entry.owner);
  const unreferencedSource = entry.role === "unreferenced" && entry.owner?.kind === "source";
  const deletable = canDeleteFile(entry);
  const description = entry.role
    ? t(unreferencedSource ? "file_view_role_desc_unreferenced_source" : `file_view_role_desc_${entry.role}`)
    : null;
  const modified = formatShortDateTime(entry.modified_at);

  const download = async () => {
    setDownloading(true);
    try {
      downloadBlob(await API.getFileViewContent(projectName, entry.path, { download: true }), entry.name);
    } catch (error) {
      useAppStore.getState().pushToast(t("file_view_download_failed", { name: entry.name, message: errMsg(error) }), "error");
    } finally {
      setDownloading(false);
    }
  };

  const header = (
    <div className="flex flex-wrap items-start gap-3 max-md:flex-col max-md:items-stretch max-md:[&_button]:min-h-10">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <h3 className="min-w-0 text-base font-semibold">
          <TruncatedText text={entry.name} />
        </h3>
        <p className="min-w-0 text-xs text-muted-foreground">
          <TruncatedText text={entry.path} />
        </p>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {entry.role ? <Badge variant="outline">{t(`file_view_role_${entry.role}`)}</Badge> : null}
          {entry.remote_only ? <Badge variant="secondary">{t("file_view_remote_only")}</Badge> : null}
          <span className="num">{formatFileSize(entry.size)}</span>
          {modified ? <span>{t("file_view_modified_at", { time: modified })}</span> : null}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {openInHost && entry.owner ? (
          <Button variant="outline" size="sm" onClick={openInHost}>
            {t(`file_view_open_${entry.owner.kind}`)}
          </Button>
        ) : null}
        <Button variant="outline" size="sm" disabled={downloading} onClick={() => void download()}>
          {downloading ? (
            <Loader2 data-icon="inline-start" aria-hidden className="animate-spin" />
          ) : (
            <Download data-icon="inline-start" aria-hidden />
          )}
          {t("file_view_download")}
        </Button>
        {deletable ? (
          <Button variant="outline" size="sm" disabled={deleting} onClick={onDelete}>
            {deleting ? (
              <Loader2 data-icon="inline-start" aria-hidden className="animate-spin" />
            ) : (
              <Trash2 data-icon="inline-start" aria-hidden />
            )}
            {t("file_view_move_to_trash")}
          </Button>
        ) : null}
      </div>
    </div>
  );

  return (
    <DetailPane header={header}>
      <div className="flex flex-col gap-4 px-6 py-4 max-md:px-4">
        {description ? <p className="text-sm text-subtle-foreground">{description}</p> : null}
        {entry.remote_only ? <p className="text-sm text-subtle-foreground">{t("file_view_remote_only_desc")}</p> : null}
        <FilePreview key={`${entry.modified_at}:${entry.size}`} projectName={projectName} entry={entry} />
      </div>
    </DetailPane>
  );
}
