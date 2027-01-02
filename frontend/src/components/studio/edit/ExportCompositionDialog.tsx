import { useAuthStore } from "@/stores/auth-store";
import { getDesktopHost } from "@/desktop/host";
import { RevealFile } from "@/desktop/RevealFile";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Clapperboard, Download, Film, Images, FileText, GalleryHorizontalEnd, Loader2, RotateCw } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { errMsg } from "@/utils/async";
import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";
import { formatRelativeTime, isJustNow } from "@/utils/date-format";
import type {
  JianyingVersion,
  RenderArtifactStatus,
  RenderDownload,
  RenderKind,
  SubtitleMode,
  TaskItem,
} from "@/types";
import type { EditTimelineIssue, TimelineNarration } from "@/types/edit-timeline";
import { useBlockedReason } from "./render/useBlockedReason";
import { useRenderArtifact, type RenderArtifactView } from "./render/useRenderArtifact";

import { useProjectsStore } from "@/stores/projects-store";
import type { EditTimelineReadout } from "@/types/edit-timeline";
import { useEditSession } from "./edit-session";
import { useStudioProject } from "../studio-context";
import { IssueList, issueLabels } from "./EditIssues";
import { composition, exportIssues } from "./render/edit-render-model";
import { ExportGaps } from "./render/ExportGaps";

const DRAFT_PATH_STORAGE_KEY = "arcreel_jianying_draft_path";
const JIANYING_VERSION_STORAGE_KEY = "arcreel_jianying_version";

const STATUS_DOT: Record<RenderArtifactStatus, string> = {
  current: "bg-good",
  stale: "bg-warn",
  missing: "bg-muted-foreground",
  blocked: "bg-destructive",
};

const formats = {
  final_cut: Film,
  jianying_draft: Clapperboard,
  animatic: GalleryHorizontalEnd,
  images: Images,
  pdf: FileText,
} as const;

interface ExportOptions {
  revision: number;
  counts: ReturnType<typeof composition>;
  refresh?: number;
  verificationError?: string | null;
  verificationPending?: boolean;
  checkSelection?: () => Promise<boolean>;
  gaps?: (withNarration: boolean) => ReactNode;
  onlyGaps?: boolean;
  reference?: boolean;
}

const isBoards = (kind: RenderKind) => kind !== "final_cut" && kind !== "jianying_draft";

interface ExportCompositionDialogProps extends ExportOptions {
  open: boolean;
  onClose: () => void;
  onClosed?: () => void;
  projectName: string;
  timelineId: string;
  timelineName: string;
  issues: readonly EditTimelineIssue[];
  labels: ReadonlyMap<string, string>;
  onSelectClip: (clipId: string) => void;
  narrationAvailable: boolean;
}

export function ExportCompositionDialog({
  open,
  onClose,
  onClosed,
  projectName,
  timelineId,
  timelineName,
  issues,
  labels,
  onSelectClip,
  narrationAvailable,
  ...options
}: ExportCompositionDialogProps) {
  const { t } = useTranslation("dashboard");
  const [kind, setKind] = useState<RenderKind>("final_cut");
  const [draftPath, setDraftPath] = useState(() => safeLocalStorageGet(DRAFT_PATH_STORAGE_KEY) ?? "");
  const desktop = getDesktopHost();
  useEffect(() => {
    if (!open || !desktop?.capabilities.jianyingDirectExport || safeLocalStorageGet(DRAFT_PATH_STORAGE_KEY)) return;
    let cancelled = false;
    void desktop.export.detectJianyingDraftDir().then(({ path }) => {
      if (!cancelled && path) setDraftPath(current => current || path);
    }).catch(() => { /* Manual selection remains available. */ });
    return () => { cancelled = true; };
  }, [desktop, open]);
  const [jianyingVersion, setJianyingVersion] = useState<JianyingVersion>(() =>
    safeLocalStorageGet(JIANYING_VERSION_STORAGE_KEY) === "5" ? "5" : "6",
  );
  const [chosenNarration, setNarration] = useState<TimelineNarration>("with_narration");
  const [burnSubtitles, setBurnSubtitles] = useState(true);
  const [busy, setBusy] = useState(false);
  const narration: TimelineNarration = narrationAvailable ? chosenNarration : "without_narration";
  const subtitles: SubtitleMode = burnSubtitles ? "burned_subtitles" : "no_subtitles";
  const listed = exportIssues(issues, { kind, narration, narrationAvailable, subtitles });
  const blockedReason = useBlockedReason(isBoards(kind) ? listed : issues, narration);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !busy) onClose();
      }}
      onOpenChangeComplete={(next) => {
        if (!next) onClosed?.();
      }}
    >
      <DialogContent size="lg" className="glass-surface h-[min(82dvh,680px)]">
        <DialogHeader>
          <DialogTitle>
            <span className="block truncate">{`${t("common:export")} · ${timelineName} · v${options.revision}`}</span>
          </DialogTitle>
        </DialogHeader>
        <RenderPanel
          key={JSON.stringify([projectName, timelineId, options.revision, kind, narration, subtitles])}
          {...options}
          projectName={projectName}
          timelineId={timelineId}
          kind={kind}
          onKindChange={setKind}
          narration={narrationAvailable ? narration : null}
          onNarrationChange={setNarration}
          burnSubtitles={burnSubtitles}
          onBurnSubtitlesChange={setBurnSubtitles}
          draftPath={draftPath}
          onDraftPathChange={setDraftPath}
          jianyingVersion={jianyingVersion}
          onJianyingVersionChange={setJianyingVersion}
          blockedReason={blockedReason}
          issueList={listed.length > 0 && (
            <IssueList title={t("export_issues_title", { count: listed.length })} listClassName="max-h-44 overflow-y-auto"
              issues={listed} labels={labels} onSelectClip={(clipId) => { if (!busy) onSelectClip(clipId); }} />
          )}
          onBusyChange={setBusy}
        />
      </DialogContent>
    </Dialog>
  );
}

function sameDownload(selected: RenderArtifactView, current: RenderArtifactView) {
  return selected.artifact_path === current.artifact_path && selected.version === current.version &&
    selected.status === current.status &&
    (!("revision" in selected) || ("revision" in current && selected.revision === current.revision));
}

// 附件由浏览器原生接收，错误响应只在隐藏框架中加载，不会替换工作台或另存为附件。
function downloadExport(url: string, expiresIn: number, onFailure: () => void) {
  const frame = document.createElement("iframe");
  frame.hidden = true;
  frame.src = url;
  const cleanup = window.setTimeout(() => frame.remove(), expiresIn * 1000);
  frame.onload = () => {
    window.clearTimeout(cleanup);
    frame.remove();
    onFailure();
  };
  document.body.appendChild(frame);
}

function RenderPanel({
  projectName,
  timelineId,
  kind,
  onKindChange,
  narration,
  onNarrationChange,
  burnSubtitles,
  onBurnSubtitlesChange,
  draftPath,
  onDraftPathChange,
  jianyingVersion,
  onJianyingVersionChange,
  blockedReason: issueBlock,
  issueList,
  onBusyChange,
  gaps, counts, revision, reference, onlyGaps, verificationError, verificationPending, checkSelection, refresh,
}: ExportOptions & {
  projectName: string;
  timelineId: string;
  kind: RenderKind;
  onKindChange: (kind: RenderKind) => void;
  narration: TimelineNarration | null;
  onNarrationChange: (narration: TimelineNarration) => void;
  burnSubtitles: boolean;
  onBurnSubtitlesChange: (burn: boolean) => void;
  draftPath: string;
  onDraftPathChange: (path: string) => void;
  jianyingVersion: JianyingVersion;
  onJianyingVersionChange: (version: JianyingVersion) => void;
  blockedReason: string | null;
  issueList: ReactNode;
  onBusyChange: (busy: boolean) => void;
}) {
  const { t, i18n } = useTranslation("dashboard");
  const draftPathId = useId();
  const draftHintId = useId();
  const kindGroupName = useId();
  const state = useRenderArtifact(
    projectName,
    timelineId,
    kind,
    narration ?? "without_narration",
    burnSubtitles ? "burned_subtitles" : "no_subtitles",
    revision,
    refresh,
  );
  const { artifact, submitting, requesting } = state;
  const submissionMessage = state.conflict ?? state.submitError;
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const busy = requesting || downloading;
  useLayoutEffect(() => {
    onBusyChange(busy);
  }, [busy, onBusyChange]);
  useLayoutEffect(() => () => onBusyChange(false), [onBusyChange]);

  const isDraft = kind === "jianying_draft";
  const desktop = getDesktopHost();
  const direct = isDraft && desktop?.capabilities.jianyingDirectExport;
  const [installed, setInstalled] = useState<string | null>(null);
  const boards = isBoards(kind);
  const missing = artifact && "missing" in artifact ? artifact.missing : [];
  const blockedReason = boards && reference ? t("export_reference")
    : missing.length ? t("export_missing_images", { units: missing.join(", ") }) : issueBlock;
  const hasFile = artifact !== null && artifact.version !== null;
  const draftReady = draftPath.trim().length > 0;
  const available = !verificationError && !verificationPending && !submitting && !state.loading && !state.loadError;
  const disabled = !available || busy;
  const canDownload = hasFile && !disabled && (!isDraft || draftReady);

  // 面板 key 隔离项目、剪法、修订、格式和渲染配置。刷新后用新快照复核，仍只下载点击时的文件。
  const downloadTarget = useRef<{ artifact: RenderArtifactView; checkSelection: ExportOptions["checkSelection"] } | null>(null);
  useLayoutEffect(() => {
    downloadTarget.current = available && artifact ? { artifact, checkSelection } : null;
    return () => { downloadTarget.current = null; };
  }, [available, artifact, checkSelection]);

  const handleDownload = async () => {
    if (!artifact || artifact.version === null || !canDownload) return;
    setDownloadError(null);
    setInstalled(null);
    setDownloading(true);
    try {
      const failed = () => setDownloadError(t("export_file_unavailable"));
      const version = artifact.version;
      let file: RenderDownload;
      if (kind === "final_cut" && "subtitles" in artifact) {
        file = { kind, version, narration: artifact.narration, subtitles: artifact.subtitles };
      } else if (kind === "jianying_draft" && "narration" in artifact) {
        file = { kind, version, narration: artifact.narration, draft_path: draftPath.trim(), jianying_version: jianyingVersion };
      } else if (boards && "revision" in artifact) {
        file = { kind, version, revision: artifact.revision };
      } else {
        return failed();
      }
      const token = await API.requestRenderToken(projectName, timelineId, file);
      const current = downloadTarget.current;
      if (!current || !sameDownload(artifact, current.artifact) ||
          (current.checkSelection && !await current.checkSelection()) ||
          downloadTarget.current?.artifact !== current.artifact) return failed();
      if (file.kind === "jianying_draft") {
        safeLocalStorageSet(DRAFT_PATH_STORAGE_KEY, file.draft_path);
        safeLocalStorageSet(JIANYING_VERSION_STORAGE_KEY, file.jianying_version);
      }
      const url = API.getRenderDownloadUrl(projectName, timelineId, file, token.download_token);
      if (direct && desktop && file.kind === "jianying_draft") {
        const result = await desktop.export.installJianyingDraft({ downloadUrl: url, draftRootDir: file.draft_path, authToken: useAuthStore.getState().token });
        setInstalled(result.installedPath);
      } else {
        downloadExport(url, token.expires_in, failed);
      }
    } catch (err) {
      setDownloadError(errMsg(err));
    } finally {
      setDownloading(false);
    }
  };

  const renderLabel = boards ? t("export_create", { format: t(`edit_render_kind_${kind}`) }) : hasFile
    ? t(isDraft ? "edit_render_reexport_draft" : "edit_render_rerender_final_cut")
    : t(isDraft ? "edit_render_export_draft" : "edit_render_render_final_cut");
  const downloadIsPrimary = !verificationError && artifact?.status === "current";
  const otherTask = submitting && revision && state.task && state.task.payload?.revision !== revision;

  const downloadButton = (
    <Button
      variant={downloadIsPrimary ? "default" : "outline"}
      onClick={() => void handleDownload()}
      disabled={!canDownload}
      title={isDraft && hasFile && !draftReady ? t("edit_render_draft_path_required") : undefined}
    >
      {downloading ? (
        <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden />
      ) : (
        <Download data-icon="inline-start" aria-hidden />
      )}
      {direct ? t(downloading ? "desktop_installing" : artifact?.status === "stale" ? "desktop_install_old" : "desktop_install")
        : t(revision && artifact?.status === "stale" ? "export_download_old" : "edit_render_download")}
    </Button>
  );
  const renderButton = (
    <Button
      variant={hasFile && downloadIsPrimary ? "outline" : "default"}
      onClick={() => void state.submit(checkSelection)}
      disabled={disabled || !artifact || blockedReason !== null}
      title={blockedReason ?? undefined}
    >
      {submitting ? (
        <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden />
      ) : (
        <RotateCw data-icon="inline-start" aria-hidden />
      )}
      {renderLabel}
    </Button>
  );

  return (
    <>
      <DialogBody>
        <div className="@container flex flex-col gap-4">
          <section data-testid="edit-composition" className="space-y-2 rounded-xl border bg-card p-3">
            <div className="flex h-2 overflow-hidden rounded-full bg-muted">
              {(["video", "image", "placeholder"] as const).map((key) =>
                <span key={key} data-edit-kind={key} style={{ flex: counts[key] }} />)}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              {(["video", "image", "placeholder"] as const).map((key) => <span key={key} className="flex items-center gap-1.5">
                <i className="size-2 rounded-xs" data-edit-kind={key} />{t(`edit_kind_${key}`)} <b>{counts[key]}</b>
              </span>)}
            </div>
          </section>
          <div role="radiogroup" aria-label={t("edit_render_kind_label")} className="space-y-2">
            {([["final_cut", "jianying_draft"], ["animatic", "images", "pdf"]] as const).map((row) => (
              <div key={row[0]} className={cn("grid gap-2", row.length === 2 ? "grid-cols-2" : "grid-cols-3")}>
                {row.map((value) => {
                  const Icon = formats[value];
                  return (
                    <KindOption key={value} name={kindGroupName} value={value} selected={kind === value}
                      disabled={busy} onSelect={onKindChange} icon={<Icon aria-hidden className="size-4" />}
                      title={t(`edit_render_kind_${value}`)} hint={t(`edit_render_kind_${value}_hint`)} />
                  );
                })}
              </div>
            ))}
          </div>

          {!boards && narration !== null && (
            <ChoiceRow
              label={t("edit_render_narration_label")}
              value={narration}
              disabled={busy || submitting}
              onChange={(value) => onNarrationChange(value === "with_narration" ? "with_narration" : "without_narration")}
              options={[
                { value: "with_narration", label: t("edit_render_narration_with") },
                { value: "without_narration", label: t("edit_render_narration_without") },
              ]}
            />
          )}
          {kind === "final_cut" && (
            <Label className="items-start">
              <Checkbox
                checked={burnSubtitles}
                disabled={busy || submitting}
                onCheckedChange={(checked) => onBurnSubtitlesChange(checked)}
              />
              <span className="flex flex-col gap-0.5">
                {t("edit_render_burn_subtitles")}
                <span className="text-xs text-muted-foreground">{t("edit_render_burn_subtitles_hint")}</span>
              </span>
            </Label>
          )}

          {issueList}
          {verificationError ? <ErrorLine text={verificationError} /> : <ArtifactStatusRow
            revision={revision}
            artifact={artifact}
            loading={state.loading}
            loadError={state.loadError}
            language={i18n.language}
          />}

          {isDraft && (
            <>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={draftPathId}>{t("draft_path")}</Label>
                <Input
                  id={draftPathId}
                  disabled={busy}
                  value={draftPath}
                  aria-describedby={draftHintId}
                  onChange={(event) => onDraftPathChange(event.target.value)}
                  placeholder={
                    navigator.userAgent.includes("Windows")
                      ? t("draft_path_default_windows")
                      : t("draft_path_default_mac")
                  }
                />
                {direct && desktop && (
                  <Button className="self-start" variant="outline" disabled={busy} onClick={() => {
                    void desktop.fs.pickDirectory({ defaultPath: draftPath || undefined }).then(path => {
                      if (path) onDraftPathChange(path);
                    }).catch(e => setDownloadError(errMsg(e)));
                  }}>{t("desktop_pick")}</Button>
                )}
                <p id={draftHintId} className="text-xs text-muted-foreground">
                  {t(direct ? "desktop_draft_hint" : "edit_render_draft_fields_hint")}
                </p>
              </div>
              <ChoiceRow
                disabled={busy}
                label={t("jianying_version")}
                value={jianyingVersion}
                onChange={(value) => onJianyingVersionChange(value === "5" ? "5" : "6")}
                options={[
                  { value: "6", label: t("jianying_v6_plus") },
                  { value: "5", label: t("jianying_v5_x") },
                ]}
              />
            </>
          )}

          {blockedReason !== null && (boards || !gaps || !onlyGaps) && <ErrorLine text={blockedReason} />}
          {!boards && gaps?.(narration === "with_narration")}
          {otherTask ? (
            <p role="status" className="text-sm text-warn">{t("export_other_revision_running")}</p>
          ) : !requesting && !submissionMessage && (
            <TaskProgress kind={kind} submitting={submitting}
              task={state.task?.status === "succeeded" && !downloadIsPrimary ? null : state.task} />
          )}
          {submissionMessage && <ErrorLine text={t("edit_render_submit_failed", { message: submissionMessage })} />}
          {installed && desktop && <RevealFile desktop={desktop} path={installed} />}
          {downloadError !== null && <ErrorLine text={t("edit_render_download_failed", { message: downloadError })} />}
        </div>
      </DialogBody>
      <DialogFooter>
        {hasFile && (downloadIsPrimary ? <>{renderButton}{downloadButton}</> : <>{downloadButton}{renderButton}</>)}
        {!hasFile && renderButton}
      </DialogFooter>
    </>
  );
}

function KindOption({
  name,
  value,
  selected,
  disabled,
  onSelect,
  icon,
  title,
  hint,
}: {
  name: string;
  value: RenderKind;
  selected: boolean;
  disabled: boolean;
  onSelect: (kind: RenderKind) => void;
  icon: ReactNode;
  title: string;
  hint: string;
}) {
  return (
    <label
      className={cn(
        "flex min-w-0 cursor-pointer items-start gap-2 rounded-xl border px-2.5 py-2.5 has-disabled:cursor-not-allowed has-disabled:opacity-50 has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
        selected ? "border-primary/60 bg-primary/10" : "border-border hover:bg-accent",
      )}
    >
      <input
        type="radio"
        name={name}
        value={value}
        checked={selected}
        disabled={disabled && !selected}
        onChange={() => onSelect(value)}
        className="sr-only"
      />
      <span className={cn("mt-0.5 shrink-0", selected ? "text-primary" : "text-muted-foreground")}>{icon}</span>
      <span className="flex min-w-0 flex-col gap-1">
        <span className="text-sm leading-tight font-medium wrap-anywhere text-foreground">{title}</span>
        <span className={cn("text-xs", selected ? "text-subtle-foreground" : "text-muted-foreground")}>{hint}</span>
      </span>
    </label>
  );
}

function ChoiceRow({
  label,
  value,
  disabled = false,
  onChange,
  options,
}: {
  label: string;
  value: string;
  disabled?: boolean;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
}) {
  const labelId = useId();
  return (
    <div className="flex flex-col gap-2">
      <span id={labelId} className="text-sm font-medium text-foreground">
        {label}
      </span>
      <RadioGroup
        aria-labelledby={labelId}
        value={value}
        disabled={disabled}
        onValueChange={(next: string) => onChange(next)}
        className="grid-flow-col justify-start"
      >
        {options.map((option) => (
          <Label key={option.value} className="mr-4">
            <RadioGroupItem value={option.value} />
            {option.label}
          </Label>
        ))}
      </RadioGroup>
    </div>
  );
}

function ArtifactStatusRow({
  revision,
  artifact,
  loading,
  loadError,
  language,
}: {
  revision?: number;
  artifact: RenderArtifactView | null;
  loading: boolean;
  loadError: string | null;
  language: string;
}) {
  const { t } = useTranslation("dashboard");
  if (loadError !== null) return <ErrorLine text={t("edit_render_status_load_failed", { message: loadError })} />;
  if (artifact === null) {
    return loading ? <p className="text-xs text-muted-foreground">{t("edit_render_status_loading")}</p> : null;
  }
  if (artifact.version === null && artifact.status === "missing") return null;
  const status = artifact.status;
  const otherFile = "revision" in artifact && artifact.version !== null && artifact.revision !== revision;
  const when = formatRelativeTime(artifact.rendered_at, language);
  const renderedJustNow = isJustNow(artifact.rendered_at);
  return (
    <div
      data-testid="edit-render-artifact-status"
      data-status={status}
      className="flex items-start gap-2.5 rounded-lg border border-border/50 bg-muted/50 px-3 py-2.5"
    >
      <span aria-hidden className={cn("mt-1.5 size-2 shrink-0 rounded-full", STATUS_DOT[status])} />
      <div className="flex min-w-0 flex-col text-sm">
        <span className="text-foreground">{otherFile
          ? artifact.revision === null ? t("export_unknown_revision_file") : t("export_other_revision_file", { revision: artifact.revision })
          : t(`edit_render_status_${status}`)}</span>
        {artifact.version !== null && (
          <span className="text-xs text-subtle-foreground">
            {renderedJustNow
              ? t("edit_render_status_meta_just_now", { version: artifact.version })
              : when
                ? t("edit_render_status_meta", { version: artifact.version, time: when })
                : t("edit_render_status_version", { version: artifact.version })}
          </span>
        )}
        {status === "stale" && artifact.version !== null && (
          <span className="text-xs text-subtle-foreground">{t("edit_render_status_stale_hint")}</span>
        )}
      </div>
    </div>
  );
}

function TaskProgress({ kind, submitting, task }: { kind: RenderKind; submitting: boolean; task: TaskItem | null }) {
  const { t } = useTranslation("dashboard");
  if (!submitting && task === null) return null;
  if (task?.status === "failed") {
    return (
      <ErrorLine
        text={t("edit_render_task_failed", { message: task.error_message ?? t("edit_render_task_failed_unknown") })}
      />
    );
  }
  let text: string;
  if (task === null) text = t("export_running");
  else if (task.status === "queued") text = t("edit_render_task_queued");
  else if (task.status === "running")
    text = t(kind === "final_cut" ? "edit_render_task_running_final_cut" : kind === "jianying_draft" ? "edit_render_task_running_draft" : "export_running");
  else if (task.status === "succeeded") text = t("edit_render_task_succeeded");
  else text = t("edit_render_task_cancelled");
  const active = submitting && task?.status !== "succeeded";
  return (
    <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      {active && <Loader2 aria-hidden className="size-3.5 animate-spin" />}
      <span>{text}</span>
    </div>
  );
}

function ErrorLine({ text }: { text: string }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {text}
    </p>
  );
}

export default function ExportSelection({ open = true, project, episode, id, revision, close, onClosed }: {
  open?: boolean; project: string; episode: number; id: string; revision: number; close: () => void; onClosed?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const settings = useStudioProject();
  const { exportRevision, timeline, view, error: sessionError, select } = useEditSession();
  const snapshot = useProjectsStore((s) => s.projectSnapshotRevisions[project] ?? 0);
  const [verified, setVerified] = useState<{ read: EditTimelineReadout; snapshot: number }>();
  const [error, setError] = useState<string>();
  const read = verified?.read ?? (view?.readout.timeline.id === id ? view.readout : undefined);
  const changed = timeline && (timeline.id !== id || timeline.revision !== revision);
  const problem = changed ? t("export_changed") : error ?? sessionError;
  const ready = open && !problem && verified?.snapshot === snapshot && exportRevision === revision && timeline?.id === id;
  const guard = useRef<AbortController | null>(null);
  // 只作废尚在复核的操作。已发出的写请求由各自的回执流程接管。
  useLayoutEffect(() => {
    if (!ready) return;
    const controller = new AbortController();
    guard.current = controller;
    return () => controller.abort();
  }, [ready, snapshot]);
  const validate = useCallback(async (signal: AbortSignal) => {
    const view = await API.getEditTimeline(project, id, { signal });
    if (view.timeline.episode !== episode || view.timeline.id !== id ||
        view.revision !== revision || view.latest_revision !== revision) {
      throw new Error(t("export_changed"));
    }
    return view;
  }, [project, episode, id, revision, t]);
  useEffect(() => {
    const controller = new AbortController();
    void validate(controller.signal).then((view) => {
      if (controller.signal.aborted) return;
      setVerified({ read: view, snapshot });
      setError(undefined);
    }).catch((err: unknown) => { if (!controller.signal.aborted) setError(errMsg(err)); });
    return () => controller.abort();
  }, [validate, snapshot]);
  const checkSelection = async () => {
    const signal = guard.current?.signal;
    if (!ready || !signal || signal.aborted) return false;
    try {
      await validate(signal);
      return !signal.aborted && (useProjectsStore.getState().projectSnapshotRevisions[project] ?? 0) === snapshot;
    } catch (err) {
      if (!signal.aborted) setError(errMsg(err));
      return false;
    }
  };
  if (!read || !settings) return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) close(); }} onOpenChangeComplete={(next) => { if (!next) onClosed?.(); }}>
      <DialogContent size="lg" className="glass-surface h-[min(82dvh,680px)]">
        <DialogHeader><DialogTitle>{t("common:export")}</DialogTitle></DialogHeader>
        <DialogBody><p role="status">{problem ?? t("edit_view_loading")}</p></DialogBody>
      </DialogContent>
    </Dialog>
  );
  const onlyGaps = read.issues.every((issue) => issue.severity !== "blocking" ||
    ["unit_deleted", "range_unknown", "video_missing", "video_short", "video_unreadable", "narration_missing"].includes(issue.code));
  return <ExportCompositionDialog open={open} onClose={close} onClosed={onClosed} projectName={project} timelineId={id} timelineName={read.timeline.name}
    counts={composition(read.clips, view?.media.schedule?.clips ?? [])}
    revision={read.revision} narrationAvailable={settings.narration_delivery === "use_tts"}
    reference={settings.generation_mode === "reference_video"} issues={read.issues}
    labels={issueLabels(read, t("edit_audio"))}
    onSelectClip={(clipId) => {
      close();
      select({ kind: read.audio_clips.some((sound) => sound.id === clipId) ? "audio" : "clip", id: clipId });
    }}
    refresh={snapshot} verificationError={problem ?? null} verificationPending={!ready && !problem} checkSelection={checkSelection}
    onlyGaps={onlyGaps} gaps={withNarration => <ExportGaps withNarration={withNarration} view={read} close={close} disabled={!ready} checkSelection={checkSelection} />} />;
}
