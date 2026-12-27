import { createPortal } from "react-dom";
import { useLocation } from "wouter";
import { settingsSectionPath } from "@/app-routes";
import { previewAspect } from "@/utils/preview-aspect";
import { PreviewActions } from "./ShotPreviewLayout";
import { useStudioStore } from "../studio-store";
import { useShotMaterial } from "./ShotViewfinder";
import type { MaterialRecord } from "@/types/materials";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, ChevronDown, Clapperboard, Copy, Download, Ellipsis, Film, ImageIcon, Scissors, Settings2, Trash2, X } from "lucide-react";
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
import { TargetCatalog, TargetOverrideControls } from "../shared/TargetOverrideControls";
import { CandidateCount } from "../shared/CandidateControls";
import { Button } from "@/components/ui/button";
import { RichPromptEditor } from "./RichPromptEditor";
import { ShotReferencePromptEditor } from "./ShotReferencePromptEditor";
import { extractLegacyVoiceoverFromPrompt } from "@/utils/prompt-richtext-doc";
import {
  buildMentionLookup,
  characterReferenceForms,
  formatSayTag,
  isSpeechMark,
  lineSpeechMarks,
  normalizeAssetName,
  PROMPT_LINE_SPLIT_RE,
  promptHasCharacterSpeech,
  speakerReferenceOf,
  splitScriptLines,
  splitSpeechLine,
} from "@/utils/reference-mentions";
import { ShotEstimateFacts, NEEDS_VIDEO_MODEL, ShotDurationConfirmation, ShotEstimateFailure, useShotEstimate } from "./ShotEstimate";
import { useModelCapabilities, type ModelCapabilities } from "@/hooks/useModelCapabilities";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import type { GenerationEstimateRequest, ProjectData, SystemConfigOptions, SystemConfigSettings, Utterance } from "@/types";
import { errMsg } from "@/utils/async";
import { estimateTotalText, memberReceiptText, skipReasonText, shotSkipReasonText, quotedCostText } from "@/components/shared/generation/generation-text";
import { useStudio, useStudioProject } from "../studio-context";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { ShotSummary } from "../script/ShotSummary";
import { ShotExcerpt, useShotTiming } from "../script/ShotForm";
import { shapes, type Shot } from "../script/content";
import { isFiltered, matchesShot, useShotRead, useShotsView, type ShotFacts } from "./episode-shots";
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
import { ShotPresence } from "./ShotPresence";
import { ShotGridSplit } from "./ShotGridSplit";
import { ShotStaleNotice } from "./ShotStaleNotice";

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
    <span data-testid="shot-inspector-id" className="shrink-0 rounded-lg bg-primary/10 px-2 py-1 font-mono text-xs font-semibold text-primary">{id}</span>
    <input aria-label={t("studio_shot_title", { id })} value={value.note ?? ""} readOnly={readOnly}
      placeholder={t("shots_title")} className="min-w-0 flex-1 truncate rounded-lg px-2 py-1 text-sm font-medium placeholder:text-muted-foreground focus:bg-muted"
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
]);

function MixedSpeechAlert() {
  const { t } = useTranslation("dashboard");
  return (
    <div
      role="alert"
      data-testid="mixed-speech-alert"
      className="flex items-start gap-2 rounded-xl border border-warn/35 bg-warn/10 px-3 py-2 text-xs leading-relaxed text-warn"
    >
      <AlertTriangle aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{t("shots_mixed_speech_warning")}</span>
    </div>
  );
}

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
        rows={2}
        disabled={disabled}
        className="min-h-14 rounded-xl border border-border/50 bg-background/85 text-sm leading-relaxed focus-visible:border-primary/50 dark:bg-background/85"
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
    refList(value.extra_reference_materials) ||
    refList(value.products_in_shot)
  );
  const defaultImage = defaultMediaModel("image", project, settings, reference, hasRefs);
  const defaultVideo = defaultMediaModel("video", project, settings, reference, hasRefs);
  const specifiedVideo = value.video_model || defaultVideo;
  const checkVideo = !!specifiedVideo || options === null;
  const caps = useModelCapabilities({
    projectName: location.project, videoBackend: value.video_model ?? null, videoResolution: value.video_resolution, enabled: !!shot && checkVideo,
    usesReferenceImages: reference, usesEndFrame: !!value.end_frame_image,
  });
  const lookup = useMemo(() => buildMentionLookup(project), [project]);
  const characterOptions = useMemo(
    () =>
      characterReferenceForms(project?.characters).map((form) => ({
        name: form.name,
        imagePath: form.asset.character_sheet ?? null,
      })),
    [project?.characters],
  );
  const legacyRefVoiceover = useMemo(
    () => (reference ? extractLegacyVoiceoverFromPrompt(value.text ?? "") : null),
    [reference, value.text],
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
  const pending = isShotDraftPending(draft);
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
  const needsBoard = !reference && !shot.video && (!shot.image || shot.status?.storyboard_status === "stale");
  const prompt = needsBoard ? "image_prompt" : "video_prompt";
  const referenceMixedSpeech =
    reference &&
    promptHasCharacterSpeech(value.text) &&
    (Boolean((value.voiceover ?? "").trim()) || Boolean(legacyRefVoiceover));

  const referenceEditor = (
    <div className="space-y-3">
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
        disabled={readOnly || draft?.saving === "split"}
        beforePreview={() => saveShotDraft(target)}
      />
      {legacyRefVoiceover && (
        <Button
          type="button"
          size="xs"
          variant="outline"
          disabled={readOnly || pending}
          data-testid="extract-legacy-voiceover"
          onClick={() => {
            const combinedVo = [legacyRefVoiceover.voiceover, value.voiceover?.trim()].filter(Boolean).join("\n");
            patch({ text: legacyRefVoiceover.cleanedPrompt, voiceover: combinedVo });
          }}
        >
          {t("shots_extract_legacy_voiceover")}
        </Button>
      )}
      <VoiceoverField
        value={value.voiceover ?? ""}
        disabled={readOnly || pending}
        onChange={(voiceover) => patch({ voiceover })}
      />
      {referenceMixedSpeech && <MixedSpeechAlert />}
    </div>
  );
  const modelMeta: ModelProps = {
    options,
    settings,
    project,
    defaultImage,
    defaultVideo,
    videoSetup: modelSetup(specifiedVideo, options?.video_backends),
  };

  return (
    <TargetCatalog>
      <div className="relative min-h-0 flex-1 overflow-y-auto p-3">
        {outside && (
          <div role="status" data-testid="shot-filtered-out" className="mb-3 space-y-2 rounded-xl bg-warn/10 p-3 text-sm text-warn">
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
        {!inlineId && !reference && project?.content_mode !== "ad" && <ShotGridSplit key={`${target.project}:${target.episode}`} shot={shot} shots={read.shots} disabled={readOnly || pending} />}
        {draft?.notice && (
          <div role="alert" className="mb-3 space-y-2 rounded-xl bg-warn/10 p-3 text-sm wrap-anywhere">
            <p>{draft.notice}</p>
            {draft.written !== undefined && (
              <Button size="sm" variant="outline" onClick={() => void reloadShotDraft(target)}>{t("common:refresh")}</Button>
            )}
            {draft.conflict && (
              <>
                <p className="font-medium">{t("script_current", { number: draft.conflict.revision })}</p>
                <ShotSummary kind={read.kind} shot={draft.conflict.current ?? undefined} />
                {draft.conflict.current && (
                  <>
                    {!reference && <p>{t("shots_image_model")} · {draft.conflict.current.image_model || t("shots_model_inherit")}</p>}
                    <p>{t("shots_video_model")} · {draft.conflict.current.video_model || t("shots_model_inherit")}</p>
                    <Button size="sm" variant="outline" disabled={readOnly} onClick={() => adoptLatest(target)}>{t("script_adopt")}</Button>
                  </>
                )}
              </>
            )}
          </div>
        )}
        {!inlineId && view.selecting && (
          <p className="mb-3 w-fit rounded-full bg-muted px-2.5 py-1 text-xs font-medium text-muted-foreground">
            {t("shots_only_this")}
          </p>
        )}
        {(reference || inlineId) && <ModelSetupStrip
          image={inlineId && needsBoard ? modelSetup(value.image_model || defaultImage, options?.image_backends) : undefined}
          video={needsBoard ? undefined : modelMeta.videoSetup} />}
        {inlineId ? (
          <div className="space-y-3 px-2 py-1">
            <fieldset disabled={readOnly || pending} className="min-w-0">
              {reference ? (
                referenceEditor
              ) : needsBoard ? (
                <label className="grid gap-2 text-sm font-medium">
                  {t("script_image_prompt")}
                  <Textarea className="min-h-36 leading-relaxed" value={value[prompt] ?? ""}
                    onChange={(event) => patch({ [prompt]: event.target.value || null })} />
                </label>
              ) : (
                <div className="grid gap-2">
                  <span className="text-sm font-medium">{t("script_video_prompt")}</span>
                  <RichPromptEditor
                    value={value.video_prompt ?? ""}
                    onChange={(next) => patch({ video_prompt: next || null })}
                    lookup={lookup}
                    characterOptions={characterOptions}
                    enableMentions={false}
                    projectName={target.project}
                    placeholder={t("script_video_prompt")}
                    ariaLabel={t("script_video_prompt")}
                    disabled={readOnly || pending}
                    compact
                  />
                </div>
              )}
            </fieldset>
            <MediaActionDock {...modelMeta} media={needsBoard ? "image" : "video"} shot={shot} value={value} patch={patch}
              disabled={readOnly || pending} dirty={needsBoard ? storyboardDirty : dirty} videoReady={videoReady}
              capsLoading={caps.loading} reference={reference} />
          </div>
        ) : reference ? (
          <section className={cardClass} aria-label={t("shots_preview_video")}>
            <h3 className="flex items-center gap-1.5 text-sm font-semibold">
              <Film aria-hidden className="size-4" />{t("shots_preview_video")}
            </h3>
            <fieldset disabled={readOnly || draft?.saving === "split"} className="min-w-0">
              {referenceEditor}
            </fieldset>
            <fieldset disabled={readOnly || pending} className="min-w-0">
              <Duration {...fields} />
            </fieldset>
            <MediaActionDock
              key={shotDraftKey(target)} media="video"
              {...modelMeta}
              value={value}
              patch={patch}
              shot={shot}
              disabled={readOnly || pending}
              dirty={dirty}
              videoReady={videoReady}
              capsLoading={caps.loading}
              reference
              snap={(duration_seconds) => patch({ duration_seconds })}
            />
          </section>
        ) : (
          <StoryboardFields key={shotDraftKey(target)} file={target.file}
            {...fields}
            {...modelMeta}
            shot={shot}
            disabled={readOnly || pending}
            dirty={dirty}
            videoReady={videoReady}
            capsLoading={caps.loading}
            storyboardDirty={storyboardDirty}
            statusFailed={read.statusFailed}
            onRefreshStatus={read.retryStatus}
          />
        )}
      </div>
      <ShotAction>
        {dirty && (
          <footer data-testid="shot-inspector-footer" className="border-t border-border p-3 text-sm">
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

const cardClass = "space-y-3 rounded-2xl bg-muted/45 p-3 ring-1 ring-border/60";
type ModelProps = {
  options: SystemConfigOptions | null | undefined;
  settings: SystemConfigSettings | undefined;
  project: ProjectData | null | undefined;
  defaultImage: string;
  defaultVideo: string;
  videoSetup: ModelSetup;
};

function StoryboardFields({
  file, kind, value, patch, disabled, caps, shot, dirty, storyboardDirty, videoReady, capsLoading, statusFailed, onRefreshStatus, ...modelMeta
}: EditorProps & ModelProps & {
  file: string;
  storyboardDirty: boolean;
  disabled: boolean; caps: ModelCapabilities; shot: ShotFacts; dirty: boolean; videoReady: boolean; capsLoading: boolean;
  statusFailed?: boolean; onRefreshStatus?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { body } = shapes[kind];
  const lines = value.utterances ?? [];
  const setLines = (utterances: Utterance[]) => patch({ utterances });
  const updateLine = (index: number, next: Utterance) =>
    setLines(lines.map((line, i) => (index === i ? next : line)));
  const well = "rounded-xl border border-border/50 bg-background/85 leading-relaxed focus-visible:border-primary/50 dark:bg-background/85";
  const { location } = useStudio();
  const [extra, setExtra] = useState<MaterialRecord[]>([]);
  const extraIds = useMemo(() => extra.map(item => item.id), [extra]);
  const project = location.project;
  const endFingerprint = useProjectsStore(s => value.end_frame_image ? s.getAssetFingerprint(value.end_frame_image) : null);
  const apply = useShotMaterial(shot.id, file);
  const defaultImage = extraIds.length
    ? defaultMediaModel("image", modelMeta.project, modelMeta.settings, false, true) : modelMeta.defaultImage;
  const dock = { ...modelMeta, defaultImage, value, patch, shot, disabled, videoReady, capsLoading };
  const lookup = useMemo(() => buildMentionLookup(modelMeta.project), [modelMeta.project]);
  const characterOptions = useMemo(
    () =>
      characterReferenceForms(modelMeta.project?.characters).map((form) => ({
        name: form.name,
        imagePath: form.asset.character_sheet ?? null,
      })),
    [modelMeta.project?.characters],
  );
  const bodyText = value[body] ?? "";
  const hasInlineDialogue =
    promptHasCharacterSpeech(value.video_prompt) || lines.some((line) => line.kind === "dialogue");
  const hasSceneVoiceover =
    Boolean((value.voiceover ?? "").trim()) || lines.some((line) => line.kind === "voiceover");
  const hasNarratorVoiceover =
    (kind === "segments" && Boolean(bodyText.trim())) ||
    (kind === "shots" && Boolean(bodyText.trim())) ||
    hasSceneVoiceover;
  const storyboardMixedSpeech = hasInlineDialogue && hasNarratorVoiceover;
  const speech = [
    kind === "segments" && bodyText.trim() && t("shots_narration"),
    kind === "shots" && bodyText.trim() && t("script_voiceover_text"),
    hasSceneVoiceover && t("script_voiceover"),
    hasInlineDialogue && t("script_line"),
  ].filter(Boolean).join(" · ");
  const contextPreview = (bodyText || value.source_text || "").replace(/\s+/g, " ").trim();

  const migrateLegacyUtterances = () => {
    // eslint-disable-next-line no-control-regex -- 对齐 formatSayTag 的单行归一规则
    const normalizeSpokenText = (raw: string) => raw.replace(/[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+/gu, " ").trim();
    const rawPromptLines = value.video_prompt ? splitScriptLines(value.video_prompt) : [];
    const avoidPromptLines: string[] = [];
    const bodyPromptLines: string[] = [];
    for (const rawLine of rawPromptLines) {
      if (/^\s*Avoid:/.test(rawLine)) {
        avoidPromptLines.push(rawLine.trimStart());
        continue;
      }
      const upgradedLine = splitSpeechLine(rawLine)
        .map((part) =>
          isSpeechMark(part) && part.syntax === "legacy" && part.speaker
            ? formatSayTag(speakerReferenceOf(part), part.text)
            : isSpeechMark(part)
              ? part.raw
              : part,
        )
        .join("");
      bodyPromptLines.push(upgradedLine);
    }
    while (bodyPromptLines.length > 0 && !bodyPromptLines[0].trim()) bodyPromptLines.shift();
    while (bodyPromptLines.length > 0 && !bodyPromptLines[bodyPromptLines.length - 1].trim()) bodyPromptLines.pop();

    const inlineSlots: { fullRef: string; baseSpeaker: string; textKey: string; consumed: boolean }[] = [];
    for (const bodyLine of bodyPromptLines) {
      for (const mark of lineSpeechMarks(bodyLine)) {
        if (mark.syntax !== "say" || !mark.speaker) continue;
        inlineSlots.push({
          fullRef: normalizeAssetName(speakerReferenceOf(mark)),
          baseSpeaker: normalizeAssetName(mark.speaker),
          textKey: normalizeSpokenText(mark.text),
          consumed: false,
        });
      }
    }

    const dialogueEntries = lines
      .filter(
        (line): line is Extract<Utterance, { kind: "dialogue" }> =>
          line.kind === "dialogue" && Boolean(line.speaker.trim()) && Boolean(line.text.trim()),
      )
      .map((line) => ({
        rawSpeaker: line.speaker.trim(),
        speaker: normalizeAssetName(line.speaker.trim()),
        rawText: line.text.trim(),
        textKey: normalizeSpokenText(line.text),
        matched: false,
      }));

    for (const entry of dialogueEntries) {
      const exactSlot = inlineSlots.find(
        (s) => !s.consumed && s.textKey === entry.textKey && s.fullRef === entry.speaker,
      );
      if (exactSlot) {
        exactSlot.consumed = true;
        entry.matched = true;
      }
    }
    for (const entry of dialogueEntries) {
      if (entry.matched || entry.speaker.includes("/")) continue;
      const baseSlot = inlineSlots.find(
        (s) => !s.consumed && s.textKey === entry.textKey && s.baseSpeaker === entry.speaker,
      );
      if (baseSlot) {
        baseSlot.consumed = true;
        entry.matched = true;
      }
    }
    const dialogueTags = dialogueEntries
      .filter((entry) => !entry.matched)
      .map((entry) => formatSayTag(entry.rawSpeaker, entry.rawText));

    const existingVoRaw = (kind === "scenes" ? (value.voiceover ?? "") : bodyText)
      .replace(PROMPT_LINE_SPLIT_RE, "\n")
      .trim();
    const existingVoLines = existingVoRaw ? existingVoRaw.split("\n") : [];
    const voEntries = lines
      .filter((line) => line.kind === "voiceover" && Boolean(line.text.trim()))
      .map((line, index) => {
        const normalizedBlock = line.text.replace(PROMPT_LINE_SPLIT_RE, "\n").trim();
        const blockLines = normalizedBlock.split("\n");
        const positions: number[] = [];
        const k = blockLines.length;
        if (k > 0 && k <= existingVoLines.length) {
          for (let i = 0; i <= existingVoLines.length - k; i += 1) {
            let ok = true;
            for (let j = 0; j < k; j += 1) {
              if (existingVoLines[i + j] !== blockLines[j]) {
                ok = false;
                break;
              }
            }
            if (ok) positions.push(i);
          }
        }
        return { index, normalizedBlock, len: k, positions, matched: false };
      });

    if (existingVoLines.length > 0 && voEntries.length > 0) {
      const n = existingVoLines.length;
      const m = voEntries.length;
      const dpLines = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
      const dpCount = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
      const choice = Array.from({ length: m }, () => new Int32Array(n + 1).fill(-2));
      for (let e = m - 1; e >= 0; e -= 1) {
        const { len, positions } = voEntries[e];
        for (let pos = n; pos >= 0; pos -= 1) {
          let bestL = dpLines[e + 1][pos];
          let bestC = dpCount[e + 1][pos];
          let bestAct = -1;
          if (pos < n) {
            const advL = dpLines[e][pos + 1];
            const advC = dpCount[e][pos + 1];
            if (advL > bestL || (advL === bestL && advC > bestC)) {
              bestL = advL;
              bestC = advC;
              bestAct = -3;
            }
          }
          if (positions.includes(pos)) {
            const takeL = len + dpLines[e + 1][pos + len];
            const takeC = 1 + dpCount[e + 1][pos + len];
            if (takeL > bestL || (takeL === bestL && takeC >= bestC)) {
              bestL = takeL;
              bestC = takeC;
              bestAct = pos;
            }
          }
          dpLines[e][pos] = bestL;
          dpCount[e][pos] = bestC;
          choice[e][pos] = bestAct;
        }
      }
      const bestMatched = new Set<number>();
      let eCursor = 0;
      let pCursor = 0;
      while (eCursor < m && pCursor <= n) {
        const act = choice[eCursor][pCursor];
        if (act >= 0) {
          bestMatched.add(eCursor);
          pCursor = act + voEntries[eCursor].len;
          eCursor += 1;
        } else if (act === -3) {
          pCursor += 1;
        } else {
          eCursor += 1;
        }
      }
      let bestTotalLines = dpLines[0][0];
      let bestTotalCount = dpCount[0][0];

      const active = voEntries.filter((entry) => entry.positions.length > 0);
      if (bestTotalCount < active.length) {
        interface VoGroup {
          len: number;
          positions: number[];
          entryIndices: number[];
          maxMatches: number;
          maxFromPos: Int32Array;
        }
        const byBlock = new Map<string, { len: number; positions: number[]; entryIndices: number[] }>();
        for (const entry of active) {
          const existingGroup = byBlock.get(entry.normalizedBlock);
          if (existingGroup) {
            existingGroup.entryIndices.push(entry.index);
          } else {
            byBlock.set(entry.normalizedBlock, {
              len: entry.len,
              positions: entry.positions,
              entryIndices: [entry.index],
            });
          }
        }
        const groups: VoGroup[] = Array.from(byBlock.values())
          .map((g) => {
            const maxFromPos = new Int32Array(g.positions.length + 1);
            for (let p = g.positions.length - 1; p >= 0; p -= 1) {
              let nextIdx = p + 1;
              while (nextIdx < g.positions.length && g.positions[nextIdx] < g.positions[p] + g.len) {
                nextIdx += 1;
              }
              maxFromPos[p] = Math.max(maxFromPos[p + 1], 1 + maxFromPos[nextIdx]);
            }
            const maxMatches = Math.min(g.entryIndices.length, maxFromPos[0]);
            return { ...g, maxMatches, maxFromPos };
          })
          .filter((g) => g.maxMatches > 0)
          .sort((a, b) => b.len - a.len || a.positions.length - b.positions.length);

        if (groups.length > 0 && groups.length <= 24) {
          const suffixLines = new Int32Array(groups.length + 1);
          const suffixCount = new Int32Array(groups.length + 1);
          for (let gIdx = groups.length - 1; gIdx >= 0; gIdx -= 1) {
            suffixLines[gIdx] = suffixLines[gIdx + 1] + groups[gIdx].maxMatches * groups[gIdx].len;
            suffixCount[gIdx] = suffixCount[gIdx + 1] + groups[gIdx].maxMatches;
          }
          const used = new Uint8Array(n);
          const groupChosenCounts = new Int32Array(groups.length);
          let steps = 0;

          const searchGroup = (
            gIdx: number,
            pIdx: number,
            chosenInGroup: number,
            accLines: number,
            accCount: number,
          ) => {
            if (steps > 16384) return;
            steps += 1;
            if (gIdx === groups.length) {
              if (accLines > bestTotalLines || (accLines === bestTotalLines && accCount > bestTotalCount)) {
                bestTotalLines = accLines;
                bestTotalCount = accCount;
                bestMatched.clear();
                for (let k = 0; k < groups.length; k += 1) {
                  const take = groupChosenCounts[k];
                  for (let c = 0; c < take; c += 1) {
                    bestMatched.add(groups[k].entryIndices[c]);
                  }
                }
              }
              return;
            }
            const grp = groups[gIdx];
            const remAllowed = Math.min(grp.maxMatches - chosenInGroup, grp.maxFromPos[pIdx]);
            const maxL = accLines + remAllowed * grp.len + suffixLines[gIdx + 1];
            const maxC = accCount + remAllowed + suffixCount[gIdx + 1];
            if (maxL < bestTotalLines || (maxL === bestTotalLines && maxC <= bestTotalCount)) {
              return;
            }
            if (chosenInGroup === grp.maxMatches || pIdx === grp.positions.length) {
              groupChosenCounts[gIdx] = chosenInGroup;
              searchGroup(gIdx + 1, 0, 0, accLines, accCount);
              groupChosenCounts[gIdx] = 0;
              return;
            }
            const startPos = grp.positions[pIdx];
            let free = true;
            for (let j = 0; j < grp.len; j += 1) {
              if (used[startPos + j]) {
                free = false;
                break;
              }
            }
            if (free) {
              for (let j = 0; j < grp.len; j += 1) used[startPos + j] = 1;
              let nextP = pIdx + 1;
              while (nextP < grp.positions.length && grp.positions[nextP] < startPos + grp.len) {
                nextP += 1;
              }
              searchGroup(gIdx, nextP, chosenInGroup + 1, accLines + grp.len, accCount + 1);
              for (let j = 0; j < grp.len; j += 1) used[startPos + j] = 0;
            }
            searchGroup(gIdx, pIdx + 1, chosenInGroup, accLines, accCount);
          };

          searchGroup(0, 0, 0, 0, 0);
        }
      }

      for (const entry of voEntries) {
        if (bestMatched.has(entry.index)) entry.matched = true;
      }
    }
    const voiceoverLines = voEntries.filter((entry) => !entry.matched).map((entry) => entry.normalizedBlock);

    if (dialogueTags.length > 0) {
      const joinedTags = dialogueTags.join(" ");
      if (bodyPromptLines.length > 0) {
        const lastIdx = bodyPromptLines.length - 1;
        bodyPromptLines[lastIdx] = [bodyPromptLines[lastIdx].trimEnd(), joinedTags].filter(Boolean).join(" ");
      } else {
        bodyPromptLines.push(joinedTags);
      }
    }
    const nextVideoPrompt = [...bodyPromptLines, ...avoidPromptLines].join("\n").replace(/^\n+|\n+$/g, "") || null;
    const nextFields: Shot = { video_prompt: nextVideoPrompt, utterances: [] };
    if (voiceoverLines.length > 0) {
      if (kind === "scenes") {
        nextFields.voiceover = [existingVoRaw, ...voiceoverLines].filter(Boolean).join("\n");
      } else {
        nextFields[body] = [existingVoRaw, ...voiceoverLines].filter(Boolean).join("\n");
      }
    }
    patch(nextFields);
  };
  return <div className="space-y-3.5 text-sm">
    <ModelSetupStrip image={modelSetup(value.image_model || defaultImage, modelMeta.options?.image_backends)} video={dock.videoSetup} />
    <section className={cardClass} aria-label={t("shots_preview_image")}>
      <h3 className="flex items-center gap-1.5 text-sm font-semibold">
        <ImageIcon aria-hidden className="size-4" />{t("shots_preview_image")}
      </h3>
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
      <ShotStaleNotice shot={shot} disabled={disabled} onRefresh={onRefreshStatus} />
      <fieldset disabled={disabled} className="min-w-0 space-y-2.5">
        <Textarea aria-label={t("script_image_prompt")} placeholder={t("script_image_prompt")} className={`${well} min-h-24`}
          value={value.image_prompt ?? ""} onChange={(e) => patch({ image_prompt: e.target.value || null })} />
        <ShotAssetRefsStrip kind={kind} value={value} patch={patch} disabled={disabled} />
      </fieldset>
      <div className="space-y-2 border-t border-border/50 pt-2.5">
        <div className="grid grid-cols-2 gap-1.5">
          <PickerButton compact projectName={project} purpose="storyboard" label={t("shots_pick_storyboard")} disabled={disabled || storyboardDirty} onPick={([item]) => apply("storyboard", item)} />
          <PickerButton compact projectName={project} purpose="extra_ref" label={t("shots_pick_extra_ref")} multiple disabled={disabled}
            onPick={items => {
              if (!items.every((item): item is MaterialRecord => "id" in item)) throw new Error(t("mat_invalid"));
              setExtra(previous => [...previous, ...items]);
            }} />
        </div>
        {extra.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {extra.map((item, i) => <Button key={i} size="xs" variant="secondary" className="h-6 rounded-full px-2 text-xs" disabled={disabled}
              onClick={() => setExtra(extra.filter((_, j) => j !== i))}>{item.name} ×</Button>)}
          </div>
        )}
      </div>
      <MediaActionDock extraIds={extraIds} media="image" {...dock} dirty={storyboardDirty} />
    </section>
    <section className={cardClass} aria-label={t("shots_preview_video")}>
      <h3 className="flex items-center gap-1.5 text-sm font-semibold">
        <Film aria-hidden className="size-4" />{t("shots_preview_video")}
      </h3>
      <fieldset disabled={disabled} className="min-w-0 space-y-3">
        <RichPromptEditor
          value={value.video_prompt ?? ""}
          onChange={(next) => patch({ video_prompt: next || null })}
          lookup={lookup}
          characterOptions={characterOptions}
          enableMentions={false}
          projectName={project}
          placeholder={t("script_video_prompt")}
          ariaLabel={t("script_video_prompt")}
          disabled={disabled}
          compact
        />
        {kind === "scenes" && (
          <VoiceoverField
            value={value.voiceover ?? ""}
            disabled={disabled}
            onChange={(voiceover) => patch({ voiceover })}
          />
        )}
        {lines.length > 0 && (
          <div className="space-y-2 border-t border-border/50 pt-2.5">
            <div className="flex flex-wrap items-center justify-between gap-1 text-xs text-muted-foreground">
              <span className="font-medium">{speech || t("shots_no_lines")}</span>
              <Button
                type="button"
                size="xs"
                variant="outline"
                data-testid="migrate-legacy-utterances"
                onClick={migrateLegacyUtterances}
              >
                {t("shots_migrate_legacy_utterances")}
              </Button>
            </div>
            <div className="space-y-1.5">
              {lines.map((line, i) => (
                <div key={i} className="flex items-start gap-1.5 rounded-xl bg-background/70 p-1.5 ring-1 ring-border/40">
                  {line.kind === "dialogue" ? (
                    <Input className="h-7 w-20 shrink-0 rounded-lg border-transparent bg-muted/60 px-2 text-xs font-medium"
                      aria-label={t("script_speaker")} placeholder={t("script_speaker")} value={line.speaker}
                      onChange={(e) => updateLine(i, { ...line, speaker: e.target.value })} />
                  ) : (
                    <span className="flex h-7 shrink-0 items-center rounded-lg bg-primary/10 px-2 text-xs font-medium text-primary">{t("script_voiceover")}</span>
                  )}
                  <Textarea className="min-h-7 flex-1 resize-none rounded-lg border-transparent bg-transparent px-1.5 py-1 text-xs leading-relaxed shadow-none focus-visible:ring-0"
                    rows={1} aria-label={t("script_line")} value={line.text}
                    onChange={(e) => updateLine(i, { ...line, text: e.target.value })} />
                  <Button variant="ghost" size="icon-xs" className="mt-0.5 shrink-0 text-muted-foreground hover:text-foreground" aria-label={t("script_delete_line")}
                    onClick={() => setLines(lines.filter((_, index) => index !== i))}><X className="size-3.5" /></Button>
                </div>
              ))}
            </div>
          </div>
        )}
        {storyboardMixedSpeech && <MixedSpeechAlert />}
        <div className="border-t border-border/50 pt-2.5">
          <Duration kind={kind} value={value} patch={patch} caps={caps} speech={speech} />
        </div>
      </fieldset>
      <div className="flex items-center justify-between gap-2 border-t border-border/50 pt-2.5 text-xs">
        <span className="font-medium text-muted-foreground">{t("mat_end_frame")}</span>
        <div className="flex items-center gap-1.5">
          {value.end_frame_image && (
            <>
              <img className="h-8 rounded-md ring-1 ring-border/60" src={API.getFileUrl(project, value.end_frame_image, endFingerprint, { width: 160 })} alt={t("mat_end_frame")} />
              <Button variant="ghost" size="xs" className="h-7 rounded-full px-2 text-xs" disabled={disabled || dirty} onClick={() => void apply("end_frame")
                .catch((e: unknown) => useAppStore.getState().pushToast(errMsg(e), "error"))}>{t("mat_clear_end")}</Button>
            </>
          )}
          <PickerButton compact projectName={project} purpose="end_frame" label={t("shots_pick_end_frame")} disabled={disabled || dirty} onPick={([item]) => apply("end_frame", item)} />
        </div>
      </div>
      <MediaActionDock media="video" {...dock} dirty={dirty} />
    </section>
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

function ModelSetupStrip({ image, video }: { image: ModelSetup; video: ModelSetup }) {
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

function MediaActionDock({
  extraIds, media, options, settings, project, value, patch, defaultImage, defaultVideo, videoSetup,
  shot, disabled, dirty, videoReady, capsLoading, reference, snap,
}: ModelProps & Pick<EditorProps, "value" | "patch"> & {
  extraIds?: string[];
  media: "image" | "video";
  shot: ShotFacts;
  disabled: boolean;
  dirty: boolean;
  videoReady: boolean;
  capsLoading: boolean;
  reference?: boolean;
  snap?: (seconds: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location, go, layout } = useStudio();
  const video = media === "video";
  const field = video ? "video_model" : "image_model";
  const defaultModel = video ? defaultVideo : defaultImage;
  const activeModel = value[field] || defaultModel;
  const setup = video ? videoSetup : modelSetup(activeModel, options?.image_backends);
  const preview = useContext(PreviewActions)?.[media];
  const [, navigate] = useLocation();
  const dock = useRef<HTMLDivElement>(null);
  const focusPicker = () => {
    if (layout.inspector === "drawer") useStudioStore.getState().setInspectorDrawerOpen(true);
    requestAnimationFrame(() => {
      const picker = dock.current?.querySelector<HTMLElement>('[data-slot="combobox-trigger"]');
      picker?.scrollIntoView({ block: "center" });
      picker?.focus();
    });
  };
  const openModels = () => go({ ...location, view: "settings", settingsTab: "models" });

  const setting = activeModel ? project?.model_settings?.[activeModel] : undefined;
  const audio = project?.video_generate_audio ?? settings?.video_generate_audio;
  const aspectRatio = project ? previewAspect(project) : null;
  const params = (video
    ? [audio !== undefined && audio !== null ? t(audio ? "shots_param_audio_on" : "shots_param_audio_off") : null]
    : [aspectRatio, setting?.quality]
  ).filter((item): item is string => Boolean(item));

  const waiting = options === undefined || (video && capsLoading);
  const needsImage = video && !reference && (!shot.image || shot.status?.storyboard_status === "stale");
  const setupHint = setup === "providers" ? t(video ? "shots_setup_video_hint" : "shots_setup_image_hint")
    : setup === "select" ? t(video ? "shots_choose_video_hint" : "shots_choose_image_hint") : null;
  return (
    <div ref={dock} className="space-y-2 border-t border-border/45 pt-2.5">
      {preview && setup && createPortal(
        <Button size="sm" className="rounded-full px-4" disabled={disabled}
          onClick={setup === "providers" ? () => navigate(settingsSectionPath("providers")) : focusPicker}>
          {setup === "providers" ? t(video ? "shots_setup_video" : "shots_setup_image")
            : t(video ? "shots_select_video_model" : "shots_select_image_model")}
        </Button>, preview)}
      {setup !== "providers" && (options || params.length > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          {options && <TargetOverrideControls media={media} options={options} project={project} defaultModel={defaultModel}
            disabled={disabled} value={value} patch={patch} />}
          {params.length > 0 && (
            <Button size="xs" variant="ghost" aria-label={t("shots_project_params")} title={t("shots_project_params")}
              className="shrink-0 gap-1 rounded-full px-2 text-xs text-muted-foreground tabular-nums hover:text-foreground"
              onClick={openModels}>
              <span>{params.join(" · ")}</span>
              <Settings2 aria-hidden className="size-3" />
            </Button>
          )}
        </div>
      )}
      <GenerateButton resource={video ? reference ? "reference_video" : "video" : "storyboard"}
        extraIds={extraIds} secondary={!video && videoReady} shot={shot} dirty={dirty} snap={snap}
        disabled={disabled || waiting || needsImage || (video && !!setup)}
        setupHint={setupHint} preview={setup ? null : preview} />
      {needsImage && !setup && !shot.image && <p className="text-xs text-muted-foreground">{t("shots_video_needs_image")}</p>}
    </div>
  );
}

export function GenerateButton({ extraIds, resource, shot, disabled, dirty, snap, retry, secondary, footer, setupHint, preview }: {
  extraIds?: string[];
  footer?: boolean;
  setupHint?: string | null;
  preview?: HTMLElement | null;
  secondary?: boolean;
  retry?: boolean;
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
  const stale = shot.status?.storyboard_status === "stale";
  const needsFreshImage = resource === "video" && stale;
  // 估算与提交共用这一份请求；换镜后键变化，旧镜的报价不会显示在新镜上。
  const selection = useMemo<GenerationEstimateRequest | null>(
    () => (episode === null || disabled || dirty || needsFreshImage ? null : { scope: "single", action, episode_id: episode, unit_ids: [shot.id], force: existing, ...(count > 1 ? { count } : {}),
      ...(action === "storyboard" && extraIds?.length ? { extra_ref_material_ids: extraIds } : {}) }),
    [action, count, extraIds, disabled, dirty, episode, existing, needsFreshImage, shot.id],
  );
  const { request, state, tiers } = useShotEstimate(selection);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const skipped = estimate && estimate.targets.length === 0 ? estimate.skipped[0] : undefined;
  const needsModel =
    action === "video"
      ? !!skipped && NEEDS_VIDEO_MODEL.has(skipped.reason)
      : skipped?.reason === "image_default_model_not_set";
  const label = retry ? t("common:retry") : action === "storyboard" && stale ? t("shots_storyboard_update") : t(`shots_${action}_${existing ? "redo" : "new"}`);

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
  const estimateFailure = !running && state?.status === "failed" && <ShotEstimateFailure failure={state} />;
  const skipHint = skipped && !(setupHint && needsModel) && !running && !skipped.request_duration_seconds
    ? shotSkipReasonText(skipped, action) : undefined;
  const title = needsFreshImage ? t("shots_video_needs_fresh_image") : skipHint;
  const hints = <>
    {setupHint && <p className="text-xs text-muted-foreground">{setupHint}</p>}
    {count > 1 && !running && <ShotEstimateFacts state={state} count={count} />}
    {needsFreshImage && !setupHint && <p className="text-xs text-muted-foreground">{t("shots_video_needs_fresh_image")}</p>}
    {tiers && !running && <ShotDurationConfirmation tiers={tiers} snap={snap} />}
    {estimateFailure}
    {skipHint && <p className="text-xs text-muted-foreground wrap-anywhere">{skipHint}</p>}
  </>;
  const actionButton = (
    <div className={footer ? "mt-auto flex w-full flex-col gap-2.5" : "min-w-28 flex-1 space-y-1"}>
      {footer && hints}
      <div className="flex items-center gap-1.5">
        {!retry && !setupHint && (footer || !disabled || running) && <CandidateCount count={count} change={setCount} disabled={disabled || running || busy} />}
        <Button
          variant={setupHint || secondary || (!estimate && !running) ? "outline" : "default"}
          className={cn("h-auto min-h-9 min-w-0 flex-1 flex-wrap justify-center px-2 whitespace-normal", footer && "py-2 disabled:opacity-90")}
          disabled={blocked}
          title={title}
          onClick={() => void submit()}
        >
          <span>{running ? t("shots_generating") : label}</span>
          {!setupHint && !running && state && state.status !== "failed" && (!skipped || skipped.request_duration_seconds) && (
            <span className="tabular-nums">{skipped ? quotedCostText(skipped) : estimateTotalText(state)}</span>
          )}
        </Button>
      </div>
      {!footer && hints}
    </div>
  );
  return <>
    {actionButton}
    {preview && createPortal(
      <div className="flex min-w-0 flex-col items-center gap-1">
        <Button size="sm" className="rounded-full px-4" disabled={blocked} title={title} onClick={() => void submit()}>
          {label}{count > 1 && ` × ${count}`}
        </Button>
        {estimateFailure}
      </div>, preview)}
  </>;
}
