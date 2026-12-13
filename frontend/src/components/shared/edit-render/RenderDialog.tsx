import { useId, useLayoutEffect, useState, type ReactNode } from "react";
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
import { formatRelativeTime, isJustNow } from "@/utils/date-format";
import { triggerBrowserDownload } from "@/utils/download";
import type {
  EditTimelineIssueRef,
  JianyingVersion,
  RenderArtifactStatus,
  RenderKind,
  SubtitleMode,
  TaskItem,
} from "@/types";
import type { TimelineNarration } from "@/types/edit-timeline";
import { useBlockedReason } from "./useBlockedReason";
import { useRenderArtifact, type RenderArtifactView } from "./useRenderArtifact";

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
  images: Images,
  pdf: FileText,
  animatic: GalleryHorizontalEnd,
} as const;

interface ExportOptions {
  revision?: number;
  gaps?: ReactNode;
  onlyGaps?: boolean;
  reference?: boolean;
}

interface RenderDialogProps extends ExportOptions {
  open: boolean;
  onClose: () => void;
  projectName: string;
  timelineId: string;
  timelineName: string;
  issues: readonly EditTimelineIssueRef[];
  narrationAvailable: boolean;
}

export function RenderDialog({
  open,
  onClose,
  projectName,
  timelineId,
  timelineName,
  issues,
  narrationAvailable,
  ...options
}: RenderDialogProps) {
  const { t } = useTranslation("dashboard");
  const [kind, setKind] = useState<RenderKind>("final_cut");
  const [draftPath, setDraftPath] = useState(() => localStorage.getItem(DRAFT_PATH_STORAGE_KEY) ?? "");
  const [jianyingVersion, setJianyingVersion] = useState<JianyingVersion>(() =>
    localStorage.getItem(JIANYING_VERSION_STORAGE_KEY) === "5" ? "5" : "6",
  );
  const [chosenNarration, setNarration] = useState<TimelineNarration>("with_narration");
  const [burnSubtitles, setBurnSubtitles] = useState(true);
  const [busy, setBusy] = useState(false);
  const narration: TimelineNarration = narrationAvailable ? chosenNarration : "without_narration";
  const subtitles: SubtitleMode = burnSubtitles ? "burned_subtitles" : "no_subtitles";
  const { reason: blockedReason } = useBlockedReason(issues, narration);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !busy) onClose();
      }}
    >
      <DialogContent size={options.revision ? "lg" : "default"}>
        <DialogHeader>
          <DialogTitle>
            <span className="block truncate">{options.revision
              ? `${t("common:export")} · ${timelineName} · v${options.revision}`
              : t("edit_render_dialog_title", { name: timelineName })}</span>
          </DialogTitle>
        </DialogHeader>
        {open && (
          <RenderPanel
            key={JSON.stringify([projectName, timelineId, options.revision, kind, narration, subtitles])}
            {...options}
            projectName={projectName}
            timelineId={timelineId}
            timelineName={timelineName}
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
            onBusyChange={setBusy}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function RenderPanel({
  projectName,
  timelineId,
  timelineName,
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
  blockedReason: videoBlock,
  onBusyChange,
  gaps, revision, reference, onlyGaps,
}: ExportOptions & {
  projectName: string;
  timelineId: string;
  timelineName: string;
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
  );
  const { artifact, submitting, requesting } = state;
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const busy = requesting || downloading;
  useLayoutEffect(() => {
    // react-doctor-disable-next-line react-doctor/no-pass-data-to-parent, react-doctor/no-pass-live-state-to-parent, react-doctor/no-prop-callback-in-effect -- 在途状态来自按版本 key 重新挂载的面板与其 useRenderArtifact，父级无法持有；父级只需据此忽略关闭请求，卸载时由下方 cleanup 复位
    onBusyChange(busy);
  }, [busy, onBusyChange]);
  useLayoutEffect(() => () => onBusyChange(false), [onBusyChange]);

  const isDraft = kind === "jianying_draft";
  const boards = kind !== "final_cut" && kind !== "jianying_draft";
  const missing = artifact && "missing" in artifact ? artifact.missing : [];
  const blockedReason = !boards ? videoBlock : reference ? t("export_reference")
    : missing.length ? t("export_missing_images", { units: missing.join(", ") }) : null;
  const hasFile = artifact !== null && artifact.version !== null;
  const draftReady = draftPath.trim().length > 0;
  const canDownload = hasFile && !downloading && (!isDraft || draftReady);

  const handleDownload = async () => {
    if (!artifact || !canDownload) return;
    setDownloadError(null);
    if (kind === "final_cut") {
      const url = "download_url" in artifact ? artifact.download_url : null;
      if (url) triggerBrowserDownload(url, `${timelineName}.mp4`);
      return;
    }

    setDownloading(true);
    try {
      const { download_token } = await API.requestExportToken(projectName, "current");
      if (kind !== "jianying_draft") {
        if (artifact.version !== null) {
          triggerBrowserDownload(API.getStoryboardDownloadUrl(projectName, timelineId, kind, artifact.version, download_token));
        }
        return;
      }
      const root = draftPath.trim();
      localStorage.setItem(DRAFT_PATH_STORAGE_KEY, root);
      localStorage.setItem(JIANYING_VERSION_STORAGE_KEY, jianyingVersion);
      triggerBrowserDownload(
        API.getJianyingDraftDownloadUrl(
          projectName,
          timelineId,
          root,
          download_token,
          jianyingVersion,
          narration ?? "without_narration",
        ),
      );
    } catch (err) {
      setDownloadError(errMsg(err));
    } finally {
      setDownloading(false);
    }
  };

  const renderLabel = boards ? t("export_create", { format: t(`edit_render_kind_${kind}`) }) : hasFile
    ? t(isDraft ? "edit_render_reexport_draft" : "edit_render_rerender_final_cut")
    : t(isDraft ? "edit_render_export_draft" : "edit_render_render_final_cut");
  const downloadIsPrimary = artifact?.status === "current";

  const downloadButton = (
    <Button
      variant={downloadIsPrimary ? "default" : "outline"}
      onClick={() => void handleDownload()}
      disabled={!canDownload || submitting}
      title={isDraft && hasFile && !draftReady ? t("edit_render_draft_path_required") : undefined}
    >
      {downloading ? (
        <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden />
      ) : (
        <Download data-icon="inline-start" aria-hidden />
      )}
      {t("edit_render_download")}
    </Button>
  );
  const renderButton = (
    <Button
      variant={hasFile && downloadIsPrimary ? "outline" : "default"}
      onClick={() => void state.submit()}
      disabled={submitting || state.loading || !artifact || blockedReason !== null}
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
          <div role="radiogroup" aria-label={t("edit_render_kind_label")} className="grid grid-cols-6 gap-2">
            {(Object.keys(formats) as RenderKind[]).map((value) => {
              if (!revision && value !== "final_cut" && value !== "jianying_draft") return null;
              const Icon = formats[value];
              return (
                <KindOption key={value} name={kindGroupName} value={value} selected={kind === value}
                  disabled={busy} onSelect={onKindChange} icon={<Icon aria-hidden className="size-4" />}
                  title={t(`edit_render_kind_${value}`)} hint={t(`edit_render_kind_${value}_hint`)} />
              );
            })}
          </div>

          {!boards && narration !== null && (
            <ChoiceRow
              label={t("edit_render_narration_label")}
              value={narration}
              disabled={submitting}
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
                disabled={submitting}
                onCheckedChange={(checked) => onBurnSubtitlesChange(checked)}
              />
              <span className="flex flex-col gap-0.5">
                {t("edit_render_burn_subtitles")}
                <span className="text-xs text-muted-foreground">{t("edit_render_burn_subtitles_hint")}</span>
              </span>
            </Label>
          )}

          <ArtifactStatusRow
            artifact={artifact}
            loading={state.loading}
            loadError={state.loadError}
            language={i18n.language}
          />

          {isDraft && (
            <>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={draftPathId}>{t("draft_path")}</Label>
                <Input
                  id={draftPathId}
                  value={draftPath}
                  aria-describedby={draftHintId}
                  onChange={(event) => onDraftPathChange(event.target.value)}
                  placeholder={
                    navigator.userAgent.includes("Windows")
                      ? t("draft_path_default_windows")
                      : t("draft_path_default_mac")
                  }
                />
                <p id={draftHintId} className="text-xs text-muted-foreground">
                  {t("edit_render_draft_fields_hint")}
                </p>
              </div>
              <ChoiceRow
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

          {blockedReason !== null && !(kind === "final_cut" && gaps && onlyGaps) && <ErrorLine text={blockedReason} />}
          {kind === "final_cut" && gaps}
          {state.submitError === null ? (
            <TaskProgress kind={kind} submitting={submitting} task={state.task} />
          ) : (
            <ErrorLine text={t("edit_render_submit_failed", { message: state.submitError })} />
          )}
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
        value === "final_cut" || value === "jianying_draft" ? "col-span-3" : "col-span-3 @md:col-span-2",
        "flex min-w-0 cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2.5 transition-colors has-disabled:cursor-not-allowed has-disabled:opacity-50 has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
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
  artifact,
  loading,
  loadError,
  language,
}: {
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
  const status = artifact.status;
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
        <span className="text-foreground">{t(`edit_render_status_${status}`)}</span>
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
  if (task === null || task.status === "queued") text = t("edit_render_task_queued");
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
