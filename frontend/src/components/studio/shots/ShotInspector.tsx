import { createPortal } from "react-dom";
import { useLocation } from "wouter";
import { settingsSectionPath } from "@/app-routes";
import { PreviewActions } from "./ShotPreviewLayout";
import { useStudioStore } from "../studio-store";
import { useShotMaterial } from "./ShotViewfinder";
import type { MaterialRecord } from "@/types/materials";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { useContext, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { AudioLines, ChevronDown, Clapperboard, Copy, Download, Ellipsis, Film, ImageIcon, PenLine, Scissors, Settings2, Trash2 } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { enqueueGeneration } from "@/actions/generation";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { ShotAssetRefsStrip } from "./ShotAssetRefsStrip";
import { useShotOrder } from "./ShotFilmstripDock";
import { TargetCatalog, useVideoOutput } from "../shared/TargetOverrideControls";
import { MediaSpecControl, ShotCountSelect, type MediaSpecProps } from "./MediaSpecControl";
import { Button } from "@/components/ui/button";
import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";
import { RichPromptEditor, type RichPromptEditorProps } from "./RichPromptEditor";
import { ShotReferencePromptEditor } from "./ShotReferencePromptEditor";
import {
  buildMentionLookup,
  extractMentions,
  hasSpokenText,
  promptHasCharacterSpeech,
} from "@/utils/reference-mentions";
import { NEEDS_VIDEO_MODEL, ShotDurationConfirmation, ShotEstimateFailure, ShotSubmitButton, useShotEstimate } from "./ShotEstimate";
import { useModelCapabilities, type ModelCapabilities } from "@/hooks/useModelCapabilities";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import type { GenerationEstimateRequest, ProjectData, SystemConfigOptions, SystemConfigSettings } from "@/types";
import { errMsg } from "@/utils/async";
import { estimateButtonCostText, memberReceiptText, skipReasonText, shotSkipReasonText } from "@/components/shared/generation/generation-text";
import { useStudio, useStudioProject } from "../studio-context";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { ShotSummary } from "../script/ShotSummary";
import { ShotExcerpt, useShotTiming } from "../script/ShotForm";
import { shapes, type Shot } from "../script/content";
import { hasShotTaskOverlay, isFiltered, matchesShot, shotPreviewMode, useShotRead, useShotsView, type ShotFacts } from "./episode-shots";
import {
  adoptLatest,
  discardShotDraft,
  editShotDraft,
  isDirty,
  isShotDraftPending,
  reloadShotDraft,
  saveShotDraft,
  shotDraftKey,
  splitShotDraft,
  useShotDrafts,
  type ShotTarget,
} from "./shot-draft";
import { NarrationAction, narrationText } from "./NarrationAction";
import { ShotPresence } from "./ShotPresence";
import { ImageEditDialog } from "../assets/dialogs/ImageEditDialog";
import { useAssetDialog } from "../assets/dialogs/useAssetDialog";
import { ShotGridSplit, useReviewableGrids } from "./ShotGridSplit";
import { SaveToGlobal } from "../shared/SaveToGlobal";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { DraftBadge, isDraftUpgradable } from "../shared/DraftBadge";
import { DraftRecoveryNotice, DraftUpgradeDock, VideoIntentControl, type VideoDockIntent } from "./DraftUpgradeControls";
import { ShotStaleBanner } from "./ShotStaleBanner";

const VIDEO_DRAFT_MODE_STORAGE_KEY = "arcreel.video_draft_mode";

function readVideoDraftMode(): "final" | "draft" {
  return safeLocalStorageGet(VIDEO_DRAFT_MODE_STORAGE_KEY) === "draft" ? "draft" : "final";
}

function useCurrentShot(inlineId?: string) {
  const { location } = useStudio();
  const read = useShotRead();
  const id = inlineId ?? (location.selection?.kind === "shot" ? location.selection.shot_id : null);
  const shot = id ? (read.shots.find((item) => item.id === id) ?? null) : null;
  return { read, id, shot };
}

/** 检查器标题：镜号是身份，固定不截断；只截短后面的摘要。 */
export function ShotInspectorTitle() {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const { read, id, shot } = useCurrentShot();
  const [view] = useShotsView();
  const { insert, write, disabled } = useShotOrder(read);
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const target = id && read.file && location.episode ? {
    id, project: location.project, episode: location.episode, kind: read.kind, file: read.file,
  } : null;
  const draft = useShotDrafts((s) => target ? s.drafts[shotDraftKey(target)] : undefined);
  if (!id || !target || !shot) return <h2 className="min-w-0 flex-1 truncate text-sm">{id ?? t("studio_inspector")}</h2>;
  const value = draft ? { ...draft.original, ...draft.patch } : shot.row;
  const readOnly = !matchesShot(shot, view) || read.revision === null || isShotDraftPending(draft);
  return <>
    <span data-testid="shot-inspector-id" className="shrink-0 rounded-lg bg-primary/10 px-2 py-1 max-md:max-w-1/3 max-md:truncate font-mono text-xs font-semibold text-primary">{id}</span>
    <input aria-label={t("studio_shot_title", { id })} value={value.note ?? ""} readOnly={readOnly}
      placeholder={t("shots_title")} className="min-w-0 flex-1 max-md:min-h-[40px] truncate rounded-lg px-2 py-1 text-sm font-medium placeholder:text-muted-foreground focus:bg-muted"
      onChange={(e) => { if (!readOnly) editShotDraft(target, shot.row, read.revision!, { note: e.target.value || null }); }} />
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={<Button size="icon-sm" variant="ghost" aria-label={t("shots_more")} />}><Ellipsis /></PopoverTrigger>
      <PopoverContent align="end" className="glass-surface w-auto overflow-hidden rounded-xl p-0">
        <div className="grid overflow-y-auto p-1.5">
          <Button variant="ghost" className="justify-start" disabled={disabled || readOnly} onClick={() => { setOpen(false); void insert("copy"); }}>
            <Copy />{t("shots_copy")}
          </Button>
          <Button variant="ghost" className="justify-start" disabled={readOnly} onClick={() => { setOpen(false); void splitShotDraft(target, value, read.revision!); }}>
            <Scissors />{t("shots_split")}
          </Button>
          {shot.image && <a className="flex items-center gap-1.5 rounded-lg px-2.5 py-2 hover:bg-muted" download href={API.getFileUrl(location.project, shot.image, null)}>
            <Download className="size-4" />{t("shots_download")}
          </a>}
          <ShotSaveActions project={location.project} shot={shot} close={() => setOpen(false)} />
          <hr className="my-1" />
          <Button variant="ghost" disabled={disabled || readOnly} className="justify-start text-destructive" onClick={() => { setOpen(false); setConfirm(true); }}>
            <Trash2 />{t("shots_delete")}
          </Button>
        </div>
      </PopoverContent>
    </Popover>
    <Dialog open={confirm} onOpenChange={setConfirm}>
      <DialogContent size="sm" className="glass-surface">
        <DialogHeader><DialogTitle>{t("script_delete", { id })}</DialogTitle></DialogHeader>
        <DialogFooter>
          <Button variant="ghost" onClick={() => setConfirm(false)}>{t("common:cancel")}</Button>
          <Button disabled={disabled || readOnly} variant="destructive" onClick={() => { setConfirm(false); void write({ op: "remove", id }); }}>
            {t("script_action_remove")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </>;
}

function ShotSaveActions({ project, shot, close }: { project: string; shot: ShotFacts; close: () => void }) {
  const { t } = useTranslation("dashboard");
  const grids = useReviewableGrids(shot);
  const action = (resource: string, media: string, id = shot.id) => (
    <SaveToGlobal key={resource + id} project={project} resource={resource} id={id}
      media={media} variant="popover" close={close} />
  );
  return <>
    {shot.image && shot.status?.storyboard_status !== "missing" && action("storyboards", t("mat_storyboard"))}
    {shot.row.end_frame_image && action("end_frames", t("mat_end_frame"))}
    {grids.map(grid => action("grids", grids.length > 1 ? t("mat_grid") + " · " + grid.id : t("mat_grid"), grid.id))}
    {shot.video && shot.status?.video_status !== "missing" &&
      action(shot.reference ? "reference_videos" : "videos", t("mat_shot_video"))}
  </>;
}

const storyboardImageFields = new Set([
  "image_prompt",
  "image_model",
  "image_resolution",
  "characters_in_segment",
  "characters_in_scene",
  "characters_in_shot",
  "scenes",
  "props",
  "products_in_shot",
  "extra_reference_materials",
  "shot_reference",
]);

function VoiceoverField({
  value,
  disabled,
  onChange,
}: {
  value: string;
  disabled?: boolean;
  onChange: (next: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">
      <span>{t("shots_voiceover_label")}</span>
      <Textarea
        aria-label={t("script_voiceover")}
        placeholder={t("shots_voiceover_placeholder")}
        rows={1}
        disabled={disabled}
        className="min-h-10 rounded-xl border border-border/55 bg-card py-2 text-sm leading-relaxed shadow-2xs focus-visible:border-primary/55 dark:bg-background/75"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

export function ShotInspector({ inlineId }: { inlineId?: string }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const { read, id, shot } = useCurrentShot(inlineId);
  const [keeping, setKeeping] = useState(false);
  const project = useStudioProject();
  const [view, updateView] = useShotsView();
  const target: ShotTarget | null =
    id && read.file && location.episode !== null
      ? { project: location.project, episode: location.episode, file: read.file, kind: read.kind, id }
      : null;
  const draft = useShotDrafts((s) => (target ? s.drafts[shotDraftKey(target)] : undefined));

  const value: Shot = draft ? { ...draft.original, ...draft.patch } : shot?.row ?? {};
  const config = useMediaModelConfig(shot?.id ?? null);
  const options = config ? config.options : config;
  const settings = config?.settings;
  const reference = read.kind === "video_units";
  const castKey = shapes[read.kind].cast;
  const refList = (field: unknown) => Array.isArray(field) && field.length > 0;
  const hasRefs = !reference && (
    (castKey ? refList(value[castKey]) : false) ||
    refList(value.scenes) ||
    refList(value.props) ||
    refList(value.extra_reference_materials) || !!value.shot_reference ||
    refList(value.products_in_shot)
  );
  const defaultImage = defaultMediaModel("image", project, settings, reference, hasRefs);
  const defaultVideo = defaultMediaModel("video", project, settings, reference, hasRefs);
  const specifiedVideo = value.video_model || defaultVideo;
  const checkVideo = !!specifiedVideo || options === null;
  const caps = useModelCapabilities({
    projectName: location.project, videoBackend: value.video_model ?? null, videoResolution: value.video_resolution, enabled: !!shot && checkVideo,
    usesReferenceImages: reference && extractMentions(value.text ?? "").length > 0,
    usesEndFrame: !!value.end_frame_image,
  });
  const lookup = useMemo(() => buildMentionLookup(project), [project]);
  const characterOptions = useMemo(
    () =>
      Object.entries(project?.characters ?? {}).map(([name, asset]) => ({
        name,
        imagePath: asset.character_sheet ?? null,
      })),
    [project?.characters],
  );

  if (read.status === "missing") {
    return (
      <div className="flex flex-col items-center justify-center px-5 py-12 text-center">
        <p className="text-xs leading-relaxed text-muted-foreground">{t("shots_missing_script_inspector")}</p>
      </div>
    );
  }
  if (!id) return <p className="p-3 text-sm text-muted-foreground">{t("studio_shot_pick")}</p>;
  if (read.status !== "ready" || !target) return <p className="p-3 text-sm text-muted-foreground">{t("studio_script_loading")}</p>;
  if (!shot) return <p role="status" className="p-3 text-sm text-muted-foreground">{t("shots_missing", { id })}</p>;

  const visible = read.shots.filter((item) => matchesShot(item, view));
  const outside = !inlineId && isFiltered(view) && !matchesShot(shot, view);
  const readOnly = outside || read.revision === null;
  const sync = draft?.sync;
  const pending = isShotDraftPending(draft);
  const splitting = isShotDraftPending(draft, "split");
  const videoReady = checkVideo && !caps.videoModelUnresolved && !caps.loading && (reference || (!!shot.image && shot.status?.storyboard_status !== "stale"));
  const dirty = isDirty(draft);
  const storyboardDirty = Boolean(draft && Object.keys(draft.patch).some((key) => storyboardImageFields.has(key)));
  const patch = (fields: Shot) => {
    if (readOnly || read.revision === null) return;
    editShotDraft(target, shot.row, read.revision, fields);
    // A standalone override can be persisted now. Never implicitly commit other edits.
    if (!dirty && Object.keys(fields).some(key => key.endsWith("_model") || key.endsWith("_resolution"))) {
      void saveShotDraft(target);
    }
  };
  const fields = { kind: read.kind, value, patch, caps };
  const needsBoard = !reference && (!shot.image || shot.status?.storyboard_status === "stale");
  const editableVoiceover = reference || read.kind === "scenes";
  const narrationCopy = narrationText(read.kind, value);
  const narration = (editableVoiceover || narrationCopy) && (
    <section className={cardClass} aria-label={t("narration_section")}>
      <h3 className="flex items-center gap-1.5 text-sm font-semibold">
        <AudioLines aria-hidden className="size-4" />{t("narration_section")}
      </h3>
      {editableVoiceover ? (
        <VoiceoverField value={value.voiceover ?? ""} disabled={readOnly || pending}
          onChange={(voiceover) => patch({ voiceover })} />
      ) : <p className="line-clamp-3 text-sm leading-relaxed wrap-anywhere">{narrationCopy}</p>}
      {narrationCopy && (
        <NarrationAction read={read} shot={shot} disabled={readOnly || pending} />
      )}
    </section>
  );
  const referenceEditor = (
    <ShotReferencePromptEditor
      key={shotDraftKey(target)}
      unit={{ unit_id: shot.id, source_text: value.source_text, pending_authoring: value.pending_authoring === true }}
      projectName={target.project}
      episode={target.episode}
      value={value.text ?? ""}
      onChange={(text) => patch({ text })}
      label={t("reference_editor_view_script")}
      dirty={dirty}
      saving={pending}
      disabled={readOnly || splitting}
      beforePreview={() => saveShotDraft(target)}
    />
  );
  const modelMeta: ModelProps = {
    options,
    settings,
    project,
    defaultImage,
    defaultVideo,
    videoSetup: modelSetup(specifiedVideo, options?.video_backends),
    voiceFallback: !!value.video_model && project?.character_voice_binding === "reference_audio"
      && caps.supportsReferenceAudio === false
      ? t(caps.voiceConsistency === "none" ? "voice_consistency_none_desc" : "shots_voice_fallback")
      : null,
  };

  return (
    <TargetCatalog>
      <div className="shot-inspector-body relative flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 max-md:overscroll-contain max-md:wrap-anywhere">
        {outside && (
          <div role="status" data-testid="shot-filtered-out" className="space-y-2 rounded-xl bg-warn/10 p-3 text-sm text-warn">
            <p>{t("shots_filtered_out")}</p>
            <div className="flex flex-wrap gap-2">
              {visible.length > 0 && (
                <Button size="sm" variant="outline"
                  onClick={() => go({ ...location, selection: { kind: "shot", shot_id: visible[0].id } })}>
                  {t("shots_locate_first")}
                </Button>
              )}
              <Button size="sm" onClick={() => updateView({ query: "", filter: "all", grid: false, selecting: false, picked: [] })}>
                {t("shots_continue_edit", { id })}
              </Button>
            </div>
          </div>
        )}
        {!inlineId && !reference && project?.content_mode !== "ad" && (
          <ShotGridSplit key={`${target.project}:${target.episode}`} shot={shot} shots={read.shots} disabled={readOnly || pending}
            stageVisible={!view.grid && !shot.image && shotPreviewMode(view.preview, shot) === "image" && !hasShotTaskOverlay(shot)} />
        )}
        {sync && "notice" in sync && sync.notice && (
          <div role="alert" className="space-y-2 rounded-xl bg-warn/10 p-3 text-sm wrap-anywhere">
            <p>{sync.notice}</p>
            {sync.status === "awaiting_readback" && (
              <Button size="sm" variant="outline" onClick={() => void reloadShotDraft(target)}>{t("common:refresh")}</Button>
            )}
            {sync.status === "conflict" && (
              <>
                <p className="font-medium">{t("script_current", { number: sync.revision })}</p>
                <ShotSummary kind={read.kind} shot={sync.current ?? undefined} />
                {sync.current && (
                  <>
                    {!reference && <p>{t("shots_image_model")} · {sync.current.image_model || t("shots_model_inherit")}</p>}
                    <p>{t("shots_video_model")} · {sync.current.video_model || t("shots_model_inherit")}</p>
                    <Button size="sm" variant="outline" disabled={readOnly} onClick={() => adoptLatest(target)}>{t("script_adopt")}</Button>
                  </>
                )}
              </>
            )}
          </div>
        )}
        {!inlineId && view.selecting && (
          <p className="w-fit rounded-full bg-muted px-2.5 py-1 text-xs font-medium text-muted-foreground">
            {t("shots_only_this")}
          </p>
        )}
        {(reference || (inlineId && !needsBoard)) && <ModelSetupStrip video={modelMeta.videoSetup} />}
        {inlineId ? (
          <div className="flex flex-col gap-3 px-2 py-1">
            <div className="flex flex-wrap items-center gap-1 empty:hidden">
              {needsBoard && <MediaScoreBadge evaluation={shot.flags?.find(item => item.resource_type === "storyboards")} prefix={t("shots_preview_image")} />}
              {(!needsBoard || shot.video) && <MediaScoreBadge evaluation={shot.flags?.find(item => item.resource_type === (reference ? "reference_videos" : "videos"))} prefix={t("shots_preview_video")} />}
            </div>
            {needsBoard && <ShotStaleBanner shot={shot} disabled={readOnly || pending} dirty={storyboardDirty}
              onRefresh={read.retryStatus} onKeepingChange={setKeeping} />}
            {needsBoard && <InlineStoryboard key={shotDraftKey(target)} {...fields} {...modelMeta} shot={shot}
              disabled={readOnly || pending} keeping={keeping} dirty={storyboardDirty} videoReady={videoReady} />}
            {(!needsBoard || shot.status?.current_video_role === "draft") && (
              <VideoCard key={shotDraftKey(target)} {...modelMeta} inline shot={shot} file={target.file} kind={read.kind} value={value} patch={patch}
                disabled={readOnly || pending} dirty={dirty} videoReady={videoReady} caps={caps} reference={reference}>
                <fieldset disabled={readOnly || pending} className="min-w-0">
                  {reference ? referenceEditor : (
                    <div className="grid gap-2">
                      <span className="text-sm font-medium">{t("script_video_prompt")}</span>
                      <RichPromptEditor value={value.video_prompt ?? ""} onChange={(next) => patch({ video_prompt: next || null })}
                        lookup={lookup} characterOptions={characterOptions} enableMentions={false}
                        enableSpeech={read.kind !== "segments"} projectName={target.project}
                        placeholder={t("script_video_prompt")} ariaLabel={t("script_video_prompt")} disabled={readOnly || pending} compact />
                    </div>
                  )}
                </fieldset>
              </VideoCard>
            )}
            {reference && narration}
          </div>
        ) : reference ? (
          <div className="space-y-3.5">
            <VideoCard key={shotDraftKey(target)} {...modelMeta} kind={read.kind} file={target.file} shot={shot} value={value} patch={patch}
              disabled={readOnly || pending} dirty={dirty} videoReady={videoReady} caps={caps}
              reference snap={(duration_seconds) => patch({ duration_seconds })}>
              <fieldset disabled={readOnly || splitting} className="min-w-0">
                {referenceEditor}
              </fieldset>
            </VideoCard>
            {narration}
          </div>
        ) : (
          <StoryboardFields key={shotDraftKey(target)} file={target.file} narration={narration} lookup={lookup} characterOptions={characterOptions}
            {...fields}
            {...modelMeta}
            shot={shot}
            disabled={readOnly || pending}
            dirty={dirty}
            videoReady={videoReady}
            storyboardDirty={storyboardDirty}
            statusFailed={read.statusFailed}
            onRefreshStatus={read.retryStatus}
          />
        )}
      </div>
      <ShotAction>
        {dirty && (
          <footer data-testid="shot-inspector-footer" className="border-t border-border p-3 text-sm max-md:bg-card">
            <div className="flex flex-wrap items-center gap-2">
              <span className="mr-auto text-xs text-muted-foreground">{t("shots_unsaved")}</span>
              <Button size="sm" variant="ghost" disabled={pending} onClick={() => discardShotDraft(target)}>{t("shots_discard")}</Button>
              <Button size="sm" disabled={readOnly || pending} onClick={() => void saveShotDraft(target)}>{t("common:save")}</Button>
            </div>
          </footer>
        )}
      </ShotAction>
    </TargetCatalog>
  );
}

function ShotAction({ children }: { children: ReactNode }) {
  return <ShotPresence className="shot-action-fold shrink-0">
    {children && <div className="min-h-0 overflow-clip">{children}</div>}
  </ShotPresence>;
}

type EditorProps = { kind: ShotTarget["kind"]; value: Shot; patch: (fields: Shot) => void };

const cardClass = "space-y-2.5 rounded-2xl bg-muted/45 p-3 ring-1 ring-border/60";
type ModelProps = {
  options: SystemConfigOptions | null | undefined;
  settings: SystemConfigSettings | undefined;
  project: ProjectData | null | undefined;
  defaultImage: string;
  defaultVideo: string;
  videoSetup: ModelSetup;
  voiceFallback: string | null;
};

// Temporary composition images belong to this shot's generation request, never to its script draft.
function useStoryboardReferences(model: ModelProps) {
  const [extra, setExtra] = useState<MaterialRecord[]>([]);
  const extraIds = useMemo(() => extra.map(item => item.id), [extra]);
  const defaultImage = extraIds.length
    ? defaultMediaModel("image", model.project, model.settings, false, true) : model.defaultImage;
  return { extra, setExtra, extraIds, defaultImage };
}

function InlineStoryboard({ kind, keeping, ...dock }: DockProps & { kind: EditorProps["kind"]; keeping: boolean }) {
  const { t } = useTranslation("dashboard");
  const { shot, value, patch, disabled, options } = dock;
  const { extra, setExtra, extraIds, defaultImage } = useStoryboardReferences(dock);
  return <>
    <ModelSetupStrip image={modelSetup(value.image_model || defaultImage, options?.image_backends)} />
    <label className="grid gap-2 text-sm font-medium">
      {t("script_image_prompt")}
      <Textarea disabled={disabled} className="min-h-36 leading-relaxed" value={value.image_prompt ?? ""}
        onChange={(event) => patch({ image_prompt: event.target.value || null })} />
    </label>
    <fieldset disabled={disabled} className="min-w-0">
      <ShotAssetRefsStrip id={shot.id} kind={kind} value={value} patch={patch} disabled={disabled} extra={extra} setExtra={setExtra} />
    </fieldset>
    <MediaActionDock {...dock} media="image" extraIds={extraIds} defaultImage={defaultImage} disabled={disabled || keeping} />
  </>;
}

function StoryboardFields({
  file, narration, lookup, characterOptions, kind, value, patch, disabled, caps, shot, dirty, storyboardDirty, videoReady, statusFailed, onRefreshStatus, ...modelMeta
}: EditorProps & ModelProps & Pick<RichPromptEditorProps, "lookup" | "characterOptions"> & {
  file: string;
  narration: ReactNode;
  storyboardDirty: boolean;
  disabled: boolean; caps: ModelCapabilities; shot: ShotFacts; dirty: boolean; videoReady: boolean;
  statusFailed?: boolean; onRefreshStatus?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { body } = shapes[kind];
  const well = "rounded-xl border border-border/55 bg-card leading-relaxed shadow-2xs focus-visible:border-primary/55 dark:bg-background/75";
  const { location } = useStudio();
  const [keeping, setKeeping] = useState(false);
  const project = location.project;
  const apply = useShotMaterial(shot.id, file);
  const { extra, setExtra, extraIds, defaultImage } = useStoryboardReferences(modelMeta);
  const dock = { ...modelMeta, defaultImage, value, patch, shot, disabled, videoReady, caps };
  const bodyText = value[body] ?? "";
  const hasInlineDialogue = promptHasCharacterSpeech(value.video_prompt);
  const hasSceneVoiceover = hasSpokenText(value.voiceover ?? "");
  const hasBodySpeech = hasSpokenText(bodyText);
  const speech = [
    kind === "segments" && hasBodySpeech && t("shots_narration"),
    kind === "shots" && hasBodySpeech && t("script_voiceover_text"),
    hasSceneVoiceover && t("script_voiceover"),
    hasInlineDialogue && t("script_line"),
  ].filter(Boolean).join(" · ");
  const { dialog, showDialog, control } = useAssetDialog<"edit">();
  const editDisabled = useActiveResourceIds("storyboard", project).has(shot.id) || disabled || storyboardDirty || keeping;
  const hasGrid = useReviewableGrids(shot).length > 0;
  const contextPreview = (bodyText || value.source_text || "").replace(/\s+/g, " ").trim();
  return <div className="space-y-3.5 text-sm">
    <ModelSetupStrip image={modelSetup(value.image_model || defaultImage, modelMeta.options?.image_backends)} video={dock.videoSetup} />
    <section className={cardClass} aria-label={t("shots_preview_image")}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="flex items-center gap-1.5 text-sm font-semibold">
          <ImageIcon aria-hidden className="size-4" />{t("shots_preview_image")}
        </h3>
        {shot.image && <Button size="xs" variant="ghost" disabled={editDisabled} onClick={() => showDialog("edit")}>
          <PenLine aria-hidden className="size-3.5" />{t("shots_image_edit")}
        </Button>}
        {dialog === "edit" && <ImageEditDialog {...control} projectName={project} resourceType="storyboard"
          resourceId={shot.id} scriptFile={file} hasImage={!!shot.image} busy={editDisabled} />}
      </div>
      {statusFailed && (
        <div role="status" className="flex items-center justify-between gap-2 rounded-xl bg-warn/10 px-2.5 py-1.5 text-xs text-muted-foreground">
          <span>{t("common:load_failed")}</span>
          {onRefreshStatus && (
            <Button size="xs" variant="outline" className="h-6 rounded-full px-2 text-xs" onClick={onRefreshStatus}>
              {t("common:retry")}
            </Button>
          )}
        </div>
      )}
      <ShotStaleBanner shot={shot} disabled={disabled} dirty={storyboardDirty}
        onRefresh={onRefreshStatus} onKeepingChange={setKeeping} />
      <fieldset disabled={disabled} className="min-w-0 space-y-2.5">
        <Textarea aria-label={t("script_image_prompt")} placeholder={t("script_image_prompt")} className={`${well} min-h-24`}
          value={value.image_prompt ?? ""} onChange={(e) => patch({ image_prompt: e.target.value || null })} />
        <ShotAssetRefsStrip id={shot.id} kind={kind} value={value} patch={patch} disabled={disabled} extra={extra} setExtra={setExtra} />
      </fieldset>
      <MediaActionDock extraIds={extraIds} media="image" {...dock} dirty={storyboardDirty} disabled={disabled || keeping} secondary={hasGrid}
        library={<PickerButton compact projectName={project} purpose="storyboard" label={t("shots_pick_storyboard_short")}
          disabled={disabled || storyboardDirty} onPick={([item]) => apply("storyboard", item)} />} />
    </section>
    <VideoCard {...dock} kind={kind} file={file} speech={speech} dirty={dirty}>
      <fieldset disabled={disabled} className="min-w-0">
        <RichPromptEditor
          value={value.video_prompt ?? ""}
          onChange={(next) => patch({ video_prompt: next || null })}
          lookup={lookup}
          characterOptions={characterOptions}
          enableMentions={false}
          enableSpeech={kind !== "segments"}
          projectName={project}
          placeholder={t("script_video_prompt")}
          ariaLabel={t("script_video_prompt")}
          disabled={disabled}
          compact
        />
      </fieldset>
    </VideoCard>
    {narration}
    <details className="group rounded-xl bg-muted/30 px-3 py-2">
      <summary className="flex cursor-pointer list-none items-center gap-2 text-xs font-medium text-muted-foreground select-none hover:text-foreground">
        <ChevronDown className="size-3.5 shrink-0 transition-transform group-open:rotate-180" />
        <span className="shrink-0">{t("shots_script_context")}</span>
        {contextPreview && <span className="min-w-0 flex-1 truncate font-normal opacity-75">{contextPreview}</span>}
      </summary>
      <fieldset disabled={disabled} className="mt-3 min-w-0 space-y-3 border-t border-border/50 pt-3">
        {kind === "shots" && <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">{t("script_section")}
          <Input className="rounded-lg bg-background/80" value={value.section ?? ""} onChange={(e) => patch({ section: e.target.value })} /></label>}
        <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">{t(`script_${body}`)}
          <Textarea className="min-h-16 rounded-lg bg-background/80 leading-relaxed" value={bodyText} onChange={(e) => patch({ [body]: e.target.value })} /></label>
        {kind !== "segments" && <ShotExcerpt value={value} patch={patch} />}
      </fieldset>
    </details>
  </div>;
}

function DurationNumber({ value, min, max, onChange }: {
  value: number | null | undefined; min: number; max: number; onChange: (n: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  // 仅暂存未输入完的数字。有效值直接进入镜头草稿，滑块和快捷操作共用它。
  const [pending, setPending] = useState<string>();
  return <div className="inline-flex items-center gap-2 font-mono tabular-nums">
    <span className="text-[11px] text-muted-foreground">{min}–{max}s</span>
    <label className="inline-flex h-7 items-center gap-1 rounded-full bg-background/85 px-2.5 ring-1 ring-border/60 focus-within:ring-primary">
      <input className="w-10 bg-transparent text-right outline-none" type="number" inputMode="numeric"
        aria-label={t("script_seconds")} min={min} max={max} step={1} value={pending ?? value ?? ""}
        onChange={e => {
          const n = e.target.valueAsNumber;
          if (Number.isInteger(n) && n >= min && n <= max) {
            setPending(undefined);
            onChange(n);
          } else setPending(e.target.value);
        }}
        onBlur={e => {
          const n = e.target.valueAsNumber;
          setPending(undefined);
          if (pending !== undefined && Number.isFinite(n)) onChange(Math.max(min, Math.min(max, Math.round(n))));
        }}
        onKeyDown={e => {
          if (e.key === "Enter") {
            e.preventDefault();
            e.currentTarget.blur();
          }
        }} />
      <span className="text-muted-foreground">s</span>
    </label>
  </div>;
}

function Duration({ kind, value, patch, caps, speech }: EditorProps & { caps: ModelCapabilities; speech?: string }) {
  const { t } = useTranslation("dashboard");
  const slots = useMemo(
    () => [...(caps.supportedDurations ?? caps.rawDurations ?? [])].sort((a, b) => a - b),
    [caps.supportedDurations, caps.rawDurations],
  );
  const timing = useShotTiming(kind, value);
  const estimate = speech === "" ? 0 : timing;
  const duration = value.duration_seconds;
  const set = (seconds: number | null) => patch({ duration_seconds: seconds });
  const segmented = slots.length >= 2 && slots.length <= 4;
  const contiguousRange = slots.length >= 5 && Number.isInteger(slots[0]) && slots.every((n, i) => n === slots[0] + i);
  const dropdown = slots.length >= 5 && !contiguousRange;
  const fixedSlot = slots.length === 1 ? slots[0] : null;
  const unsupported = duration != null && slots.length > 0 && !slots.includes(duration);
  const needsLonger = estimate > (duration ?? 0);
  const maxSlot = slots.at(-1) ?? null;

  // 离散档位模型只推荐合法档位：台词偏长时选能覆盖估算的最小档位，否则选最接近的合法档位。
  const fitSlot = (target: number) => slots.find((n) => n >= target) ?? null;
  const nearestSlot = duration != null && slots.length > 0
    ? slots.reduce((a, b) => (Math.abs(a - duration) < Math.abs(b - duration) ? a : b))
    : null;
  const suggested = unsupported
    ? (needsLonger ? fitSlot(estimate) : null) ?? nearestSlot
    : needsLonger
      ? (slots.length > 0 ? fitSlot(estimate) : estimate)
      : null;
  const exceedsMax = needsLonger && maxSlot !== null && estimate > maxSlot;

  const hintParts: string[] = [];
  if (unsupported) hintParts.push(t("shots_duration_unsupported", { n: duration }));
  if (needsLonger) hintParts.push(t("shots_duration_speech_hint", { speech: speech ?? t("shots_dialogue"), n: estimate }));
  if (exceedsMax) hintParts.push(t("shots_duration_split_hint", { max: maxSlot }));
  const actionLabel = suggested == null
    ? null
    : unsupported
      ? t("shots_duration_use", { n: suggested })
      : duration
        ? t("shots_extend", { n: suggested })
        : t("script_estimate", { count: suggested });

  return (
    <div className="space-y-1.5 text-xs">
      <div className="flex min-h-7 items-center justify-between gap-2">
        <span className="font-medium text-muted-foreground">{t("shots_duration")}</span>
        {fixedSlot !== null ? (
          duration === fixedSlot ? (
            <span className="rounded-full bg-background/85 px-2.5 py-1 font-mono text-xs tabular-nums ring-1 ring-border/50">
              {fixedSlot}s
            </span>
          ) : (
            <Button size="xs" variant="outline" className="h-7 rounded-full px-2.5 font-mono text-xs tabular-nums"
              onClick={() => set(fixedSlot)}>
              {t("shots_duration_use", { n: fixedSlot })}
            </Button>
          )
        ) : segmented ? (
          <SegmentedControl className="shot-seg" variant="square" label={t("script_seconds")}
            value={duration != null && slots.includes(duration) ? String(duration) : ""}
            options={slots.map((n) => ({ value: String(n), label: n + "s" }))}
            onChange={(v) => set(Number(v))} />
        ) : contiguousRange ? (
          <DurationNumber min={slots[0]} max={slots[slots.length - 1]} value={duration} onChange={set} />
        ) : dropdown ? (
          <Select
            value={duration != null && slots.includes(duration) ? String(duration) : null}
            onValueChange={(v) => { if (v) set(Number(v)); }}
          >
            <SelectTrigger size="sm" aria-label={t("script_seconds")}
              className="h-7 min-w-[4.5rem] rounded-full border-border/50 bg-background/85 px-2.5 font-mono text-xs tabular-nums dark:bg-background/85">
              <SelectValue placeholder={duration != null ? `${duration}s` : t("shots_duration_select")} />
            </SelectTrigger>
            <SelectContent align="end" className="max-h-60 min-w-[5.5rem]">
              {slots.map((n) => (
                <SelectItem key={n} value={String(n)} className="font-mono text-xs tabular-nums">
                  {n}s
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : (
          <div className="inline-flex h-7 items-center gap-1 rounded-lg border border-border/60 bg-background/85 px-2 focus-within:border-primary/50">
            <input className="w-10 bg-transparent text-right font-mono text-xs tabular-nums outline-none"
              type="number" min={1} aria-label={t("script_seconds")} value={duration ?? ""}
              onChange={(e) => set(e.target.value ? Number(e.target.value) : null)} />
            <span className="text-[11px] text-muted-foreground">s</span>
          </div>
        )}
      </div>
      {contiguousRange && <input type="range" aria-label={t("script_seconds")} min={slots[0]} max={slots[slots.length - 1]}
        step={1} value={duration ?? slots[0]} onChange={e => set(e.target.valueAsNumber)}
        className="block h-5 w-full cursor-pointer accent-primary disabled:cursor-default disabled:opacity-50" />}
      {hintParts.length > 0 || actionLabel ? (
        <div className="flex flex-wrap items-center justify-between gap-1.5 rounded-lg bg-background/60 px-2.5 py-1.5 text-[11px] text-muted-foreground">
          <span className="min-w-0 flex-1">{hintParts.join(" · ")}</span>
          {actionLabel && suggested != null && (
            <Button size="xs" variant="secondary" className="h-6 shrink-0 rounded-full px-2 text-[11px]" onClick={() => set(suggested)}>
              {actionLabel}
            </Button>
          )}
        </div>
      ) : speech !== "" && <div aria-hidden className="h-9" />}
    </div>
  );
}

type ModelSetup = "providers" | "select" | undefined;

function modelSetup(model: string, backends?: string[]): ModelSetup {
  if (model || !backends) return undefined;
  return backends.length ? "select" : "providers";
}

function ModelSetupStrip({ image, video }: { image?: ModelSetup; video?: ModelSetup }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const [, navigate] = useLocation();
  if (!image && !video) return null;
  const onConfigure = () => image === "providers" || video === "providers"
    ? navigate(settingsSectionPath("providers"))
    : go({ ...location, view: "settings", settingsTab: "models" });
  return (
    <div className="flex w-full items-center justify-between gap-2 rounded-xl border border-warn/25 bg-warn/8 py-2 pr-2 pl-3">
      <span className="inline-flex min-w-0 items-center gap-1.5 text-xs font-medium text-foreground/90">
        {video ? <Clapperboard aria-hidden className="size-3.5 shrink-0 text-warn" /> : <ImageIcon aria-hidden className="size-3.5 shrink-0 text-warn" />}
        <span className="truncate">{t(image && video ? "shots_needs_models" : video ? "shots_needs_video_model" : "shots_needs_image_model")}</span>
      </span>
      <Button size="xs" variant="outline" className="shrink-0 rounded-full" onClick={onConfigure}>
        <Settings2 aria-hidden />{t("shots_configure")}
      </Button>
    </div>
  );
}

type DockProps = ModelProps & Pick<EditorProps, "value" | "patch"> & {
  extraIds?: string[];
  library?: ReactNode;
  shot: ShotFacts;
  disabled: boolean;
  dirty: boolean;
  videoReady: boolean;
  caps: ModelCapabilities;
  reference?: boolean;
  secondary?: boolean;
  snap?: (seconds: number) => void;
};

function VideoCard({ children, inline, file, kind, speech, ...dock }: DockProps & {
  children: ReactNode; inline?: boolean; file: string; kind: EditorProps["kind"]; speech?: string;
}) {
  const { t } = useTranslation("dashboard");
  const { shot, dirty, disabled, reference, caps, value, patch } = dock;
  const { location: { project } } = useStudio();
  const apply = useShotMaterial(shot.id, file);
  const endFingerprint = useProjectsStore(s => value.end_frame_image ? s.getAssetFingerprint(value.end_frame_image) : null);
  const status = shot.status;
  const currentDraft = status?.current_video_role === "draft";
  const canUpgrade = currentDraft && isDraftUpgradable(status.current_video_draft_status);
  const [preference, setPreference] = useState(readVideoDraftMode);
  const [upgradeSelected, setUpgradeSelected] = useState(true);
  const intent: VideoDockIntent = canUpgrade && upgradeSelected && !dirty ? "upgrade"
    : caps.draft?.supported ? preference : "final";
  const focusGenerateRef = useRef(false);
  const change = (next: VideoDockIntent) => {
    setUpgradeSelected(next === "upgrade");
    if (next !== "upgrade") {
      setPreference(next);
      safeLocalStorageSet(VIDEO_DRAFT_MODE_STORAGE_KEY, next);
    }
  };
  const output = useVideoOutput({
    caps, project: dock.project, model: value.video_model || dock.defaultVideo,
    selected: value.video_resolution, mode: preference,
  });
  const switchToFinal = () => {
    focusGenerateRef.current = true;
    change("final");
  };
  return (
    <section className={inline ? "space-y-2.5" : cardClass} aria-label={t("shots_preview_video")}>
      {(!inline || currentDraft || status?.current_video_upgraded_from_version != null) && (
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <h3 className="flex items-center gap-1.5 text-sm font-semibold">
            <Film aria-hidden className="size-4" />{t("shots_preview_video")}
          </h3>
          <DraftBadge showExpiry stageRole={status?.current_video_role} draftStatus={status?.current_video_draft_status}
            draftResolution={status?.current_video_draft_resolution} expiresAt={status?.current_video_draft_expires_at}
            upgradedFromVersion={status?.current_video_upgraded_from_version} />
        </div>
      )}
      {children}
      <fieldset disabled={disabled} className="min-w-0">
        <Duration kind={kind} value={value} patch={patch} caps={caps} speech={speech} />
      </fieldset>
      {!reference && (
        <div className="flex items-center justify-between gap-2 text-xs">
          <span className="font-medium text-muted-foreground">{t("mat_end_frame")}</span>
          <div className="flex items-center gap-1.5">
            {value.end_frame_image && (
              <>
                <img className="h-8 rounded-md ring-1 ring-border/60" src={API.getFileUrl(project, value.end_frame_image, endFingerprint, { width: 160 })} alt={t("mat_end_frame")} />
                <Button variant="ghost" size="xs" className="h-7 rounded-full px-2 text-xs" disabled={disabled || dirty} onClick={() => void apply("end_frame")
                  .catch((e: unknown) => useAppStore.getState().pushToast(errMsg(e), "error"))}>{t("mat_clear_end")}</Button>
              </>
            )}
            <PickerButton dashed projectName={project} purpose="end_frame" label={t("shots_pick_end_frame")} disabled={disabled || dirty} onPick={([item]) => apply("end_frame", item)} />
          </div>
        </div>
      )}
      <div className="space-y-2.5 border-t border-border/50 pt-2.5">
        {(canUpgrade || output) && <VideoIntentControl full value={intent} onChange={change}
          upgrade={canUpgrade} draft={output?.draft} dirty={dirty} />}
        {intent === "upgrade" && status ? (
          <DraftUpgradeDock id={shot.id} status={status} resource={reference ? "reference_video" : "video"} disabled={disabled} />
        ) : <>
          {currentDraft && !canUpgrade ? (
            <DraftRecoveryNotice status={status} onUseFinal={intent === "draft" && !disabled ? switchToFinal : undefined} />
          ) : intent === "draft" && caps.draft?.can_upgrade && !!caps.draft.ttl_hours && (
            <p className="rounded-lg border border-border/50 bg-muted/40 px-2 py-1.5 text-xs text-muted-foreground">
              {t("video_draft_ttl", { days: caps.draft.ttl_hours / 24, resolution: output?.draft })}
            </p>
          )}
          <MediaActionDock {...dock} media="video" videoOutput={output} focusGenerateRef={focusGenerateRef} />
        </>}
      </div>
    </section>
  );
}

function MediaActionDock({
  extraIds, library, media, options, settings, project, value, patch, defaultImage, defaultVideo, videoSetup, voiceFallback,
  shot, disabled, dirty, videoReady, caps, reference, snap, secondary, videoOutput, focusGenerateRef,
}: DockProps & {
  media: "image" | "video";
  videoOutput?: ReturnType<typeof useVideoOutput>;
  focusGenerateRef?: RefObject<boolean>;
}) {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  const video = media === "video";
  const field = video ? "video_model" : "image_model";
  const defaultModel = video ? defaultVideo : defaultImage;
  const activeModel = value[field] || defaultModel;
  const setup = video ? videoSetup : modelSetup(activeModel, options?.image_backends);
  const preview = useContext(PreviewActions)?.[media];
  const [, navigate] = useLocation();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const focusPicker = () => {
    if (layout.inspector === "drawer") useStudioStore.getState().setInspectorDrawerOpen(true);
    requestAnimationFrame(() => {
      triggerRef.current?.scrollIntoView({ block: "center" });
      triggerRef.current?.click();
    });
  };
  const audio = project?.video_generate_audio ?? settings?.video_generate_audio;
  const waiting = options === undefined || (video && caps.loading);
  const needsImage = video && !reference && (!shot.image || shot.status?.storyboard_status === "stale");
  const setupHint = setup === "providers" ? t(video ? "shots_setup_video_hint" : "shots_setup_image_hint")
    : setup === "select" ? t(video ? "shots_choose_video_hint" : "shots_choose_image_hint") : null;
  return (
    <div className={video ? "space-y-2.5" : "space-y-2.5 border-t border-border/50 pt-2.5"}>
      {preview && setup && createPortal(
        <Button size="sm" className="rounded-full px-4" disabled={disabled}
          onClick={setup === "providers" ? () => navigate(settingsSectionPath("providers")) : focusPicker}>
          {setup === "providers" ? t(video ? "shots_setup_video" : "shots_setup_image")
            : t(video ? "shots_select_video_model" : "shots_select_image_model")}
        </Button>, preview)}
      {video && voiceFallback && <p role="status" className="text-xs text-warn">{voiceFallback}</p>}
      <GenerateButton resource={video ? reference ? "reference_video" : "video" : "storyboard"}
        spec={setup === "providers" ? undefined : { media, options, project, defaultModel, disabled, value, patch,
          videoOutput, audio, resolvedResolution: video ? caps.resolvedResolution : undefined }}
        triggerRef={triggerRef} library={library} extraIds={extraIds} secondary={!video && !!shot.image && (videoReady || secondary)}
        shot={shot} dirty={dirty} snap={snap}
        videoMode={videoOutput?.mode} resolution={videoOutput?.resolution} focusGenerateRef={focusGenerateRef}
        disabled={disabled || waiting || needsImage || (video && !!setup)}
        setupHint={setupHint} preview={setup ? null : preview} />
      {needsImage && !setup && !shot.image && <p className="text-xs text-muted-foreground">{t("shots_video_needs_image")}</p>}
    </div>
  );
}

export function GenerateButton({ spec, triggerRef, library, extraIds, resource, shot, disabled, dirty, snap, retry, secondary, footer, setupHint, preview, videoMode, resolution, focusGenerateRef }: {
  extraIds?: string[];
  spec?: MediaSpecProps;
  triggerRef?: RefObject<HTMLButtonElement | null>;
  library?: ReactNode;
  footer?: boolean;
  setupHint?: string | null;
  preview?: HTMLElement | null;
  secondary?: boolean;
  retry?: boolean;
  videoMode?: "final" | "draft";
  resolution?: string;
  focusGenerateRef?: RefObject<boolean>;
  resource: "storyboard" | "video" | "reference_video"; shot: ShotFacts; disabled: boolean; dirty: boolean; snap?: (seconds: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const project = location.project;
  const episode = location.episode;
  const action = resource === "reference_video" ? "video" : resource;
  const existing = action === "storyboard" ? !!shot.image : !!shot.video;
  const running = useActiveResourceIds(resource, project).has(shot.id);
  const [busy, setBusy] = useState(false);
  const [count, setCount] = useState(1);
  const button = useRef<HTMLButtonElement>(null);
  const draftMode = videoMode === "draft";
  const stale = shot.status?.storyboard_status === "stale";
  const needsFreshImage = resource === "video" && stale;
  // 估算与提交共用这一份请求；换镜后键变化，旧镜的报价不会显示在新镜上。
  const selection = useMemo<GenerationEstimateRequest | null>(
    () => (episode === null || disabled || dirty || needsFreshImage ? null : { scope: "single", action, episode_id: episode, unit_ids: [shot.id], force: existing, ...(count > 1 ? { count } : {}),
      ...(draftMode ? { draft: true } : {}),
      ...(resolution ? { resolution } : {}),
      ...(action === "storyboard" && extraIds?.length ? { extra_ref_material_ids: extraIds } : {}) }),
    [action, count, draftMode, resolution, extraIds, disabled, dirty, episode, existing, needsFreshImage, shot.id],
  );
  const { request, state, tiers } = useShotEstimate(selection);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const skipped = estimate && estimate.targets.length === 0 ? estimate.skipped[0] : undefined;
  const needsModel =
    action === "video"
      ? !!skipped && NEEDS_VIDEO_MODEL.has(skipped.reason)
      : skipped?.reason === "image_default_model_not_set";
  const redo = existing && !(videoMode === "final" && shot.status?.current_video_role === "draft");
  const videoLabel = draftMode ? "shots_video_draft" : videoMode === "final" ? "shots_video_final" : "shots_video";
  const label = retry ? t("common:retry")
    : action === "video" ? t(`${videoLabel}_${redo ? "redo" : "new"}${count > 1 ? "_multiple" : ""}`, { count })
    : stale ? t("shots_storyboard_update")
    : !existing ? t("shots_storyboard_new")
    : count > 1 ? t("shots_storyboard_redo_multiple", { count }) : t("shots_storyboard_redo");
  const cost = estimateButtonCostText(state);
  const unit = action === "storyboard" ? "shots_count_images" : "shots_count_videos";

  const submit = async () => {
    if (!request || busy) return;
    if (isResourceBusy(resource, project, shot.id)) {
      useAppStore.getState().pushToast(t("candidate_conflict"), "info");
      return;
    }
    setBusy(true);
    const { pushToast } = useAppStore.getState();
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, request);
      if (batch.members.some(m => m.receipt === "submitted" && m.task_id)) setCount(1);
      const member = batch.members[0];
      const submitted = member?.receipt === "submitted" && !!member.task_id;
      pushToast(`${shot.id} · ${member ? memberReceiptText(member, (reason) => shotSkipReasonText(reason, action)) : skipReasonText({ reason: "reuse" })}`, submitted ? "success" : "info");
    } catch (error) {
      pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const blocked = !!setupHint || needsFreshImage || disabled || dirty || running || busy || !estimate?.targets.length;
  useEffect(() => {
    if (!focusGenerateRef?.current || state?.status === "loading") return;
    focusGenerateRef.current = false;
    if (!blocked) button.current?.focus();
  }, [blocked, focusGenerateRef, state, videoMode]);
  const estimateFailure = !running && state?.status === "failed" && <ShotEstimateFailure failure={state} />;
  const skipHint = skipped && !(setupHint && needsModel) && !running && !skipped.request_duration_seconds
    ? shotSkipReasonText(skipped, action) : undefined;
  const title = needsFreshImage ? t("shots_video_needs_fresh_image") : skipHint;
  const hints = <>
    {setupHint && <p className="text-xs text-muted-foreground">{setupHint}</p>}
    {needsFreshImage && !setupHint && <p className="text-xs text-muted-foreground">{t("shots_video_needs_fresh_image")}</p>}
    {tiers && !running && <ShotDurationConfirmation tiers={tiers} snap={snap} />}
    {estimateFailure}
    {skipHint && <p className="text-xs text-muted-foreground wrap-anywhere">{skipHint}</p>}
  </>;
  const countPicker = !retry && !setupHint && (footer || !disabled || running || !!spec?.options) && <ShotCountSelect unit={unit} count={count}
    change={setCount} disabled={disabled || running || busy} />;
  const actionButton = (
    <div className={footer ? "mt-auto flex w-full flex-col gap-2.5" : "min-w-0 flex-1 space-y-2.5"}>
      {footer && hints}
      {spec && <div className="flex min-h-8 items-center justify-between gap-2">
        <MediaSpecControl spec={spec} triggerRef={triggerRef} unpriced={!!estimate?.targets.length && !cost &&
          !estimate.targets.every(target => target.billing_mode === "subscription")} />
        {countPicker}
      </div>}
      <div className="flex items-center gap-2">
        {library}
        {!spec && countPicker}
        <ShotSubmitButton
          label={running ? t("shots_generating") : label} cost={setupHint || running ? null : cost}
          ref={button}
          variant={setupHint || secondary ? "outline" : "default"}
          className={cn("h-auto min-h-9 min-w-0 flex-1 flex-wrap justify-center px-2 text-[0.8rem] whitespace-normal", footer && "py-2 disabled:opacity-90")}
          disabled={blocked}
          title={title}
          onClick={() => void submit()}
        />
      </div>
      {!footer && hints}
    </div>
  );
  return <>
    {actionButton}
    {preview && createPortal(
      <div className="flex min-w-0 flex-col items-center gap-1">
        <Button size="sm" className="rounded-full px-4" disabled={blocked} title={title} onClick={() => void submit()}>
          {label}{count > 1 && action === "storyboard" && (!existing || stale) && ` · ${t(unit, { count })}`}
        </Button>
        {estimateFailure}
      </div>, preview)}
  </>;
}
