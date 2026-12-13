import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Clapperboard, Expand, Film, ImageIcon, Settings2 } from "lucide-react";
import { API } from "@/api";
import { enqueueGeneration } from "@/actions/generation";
import { CrossfadeImage } from "@/components/canvas/shared/CrossfadeImage";
import { ProviderModelSelect } from "@/components/shared/model-config/ProviderModelSelect";
import { Button } from "@/components/ui/button";
import { ReferenceVideoCard } from "@/components/canvas/reference/ReferenceVideoCard";
import { ShotDurationConfirmation, ShotEstimateFailure, useShotEstimate } from "./ShotEstimate";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import type { GenerationEstimateRequest, SystemConfigOptions } from "@/types";
import { errMsg } from "@/utils/async";
import { estimateTotalText, memberReceiptText, skipReasonText, quotedCostText } from "@/components/shared/generation/generation-text";
import { useStudio, useStudioProject } from "../studio-context";
import { ShotSummary } from "../script/ScriptHistory";
import { ShotDuration, ShotExcerpt, ShotForm } from "../script/ShotForm";
import type { Shot } from "../script/content";
import { isFiltered, matchesShot, useEpisodeScript, useShotsView, type ShotFacts } from "./episode-shots";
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
import { ShotGridSplit } from "./ShotGridSplit";

/** 估算返回这些原因时，视频操作改为「需要视频模型」并给出配置入口。 */
const NEEDS_VIDEO_MODEL = new Set([
  "video_default_model_not_set",
  "reference_capability_unavailable",
  "reference_supported_durations_missing",
  "video_capability_unavailable",
  "video_capability_reference_unavailable",
  "video_supported_durations_missing",
]);

function useCurrentShot() {
  const { location } = useStudio();
  const read = useEpisodeScript();
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const shot = id ? (read.shots.find((item) => item.id === id) ?? null) : null;
  return { read, id, shot };
}

/** 检查器标题：镜号是身份，固定不截断；只截短后面的摘要。 */
export function ShotInspectorTitle() {
  const { t } = useTranslation("dashboard");
  const { id, shot } = useCurrentShot();
  if (!id) return <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{t("studio_inspector")}</h2>;
  return (
    <h2 className="flex min-w-0 flex-1 items-baseline gap-2 text-sm font-semibold" aria-label={t("studio_shot_title", { id })}>
      <span data-testid="shot-inspector-id" className="shrink-0 font-mono tabular-nums">{id}</span>
      {shot?.excerpt ? <span className="min-w-0 truncate font-normal text-muted-foreground">{shot.excerpt}</span> : null}
    </h2>
  );
}

let optionsCache: { revision: number; promise: Promise<SystemConfigOptions | null> } | null = null;

/** 镜头模型沿用项目设置里的同一份可选模型。成功结果按模型配置修订缓存；失败不缓存，换镜即重读。 */
function useMediaModelOptions(shotId: string) {
  const revision = useAppStore((s) => s.capabilitiesRevision);
  const [options, setOptions] = useState<SystemConfigOptions | null>(null);
  useEffect(() => {
    if (optionsCache?.revision !== revision) {
      const promise = API.getSystemConfig()
        .then((res) => res.options)
        .catch(() => {
          // 旧请求的失败不能使更新的配置失效。
          if (optionsCache?.promise === promise) optionsCache = null;
          return null;
        });
      optionsCache = { revision, promise };
    }
    let live = true;
    void optionsCache.promise.then((value) => {
      if (live) setOptions(value);
    });
    return () => {
      live = false;
    };
  }, [revision, shotId]);
  return options;
}

export function ShotInspector() {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const { read, id, shot } = useCurrentShot();
  const project = useStudioProject();
  const [view, updateView] = useShotsView();
  const target: ShotTarget | null =
    id && read.file && location.episode !== null
      ? { project: location.project, episode: location.episode, file: read.file, kind: read.kind, id }
      : null;
  const draft = useShotDrafts((s) => (target ? s.drafts[shotDraftKey(target)] : undefined));

  if (!id) return <p className="p-3 text-sm text-muted-foreground">{t("studio_shot_pick")}</p>;
  if (read.status !== "ready" || !target) return <p className="p-3 text-sm text-muted-foreground">{t("studio_script_loading")}</p>;
  if (!shot) return <p role="status" className="p-3 text-sm text-muted-foreground">{t("shots_missing", { id })}</p>;

  const visible = read.shots.filter((item) => matchesShot(item, view));
  const outside = isFiltered(view) && !matchesShot(shot, view);
  const readOnly = outside || read.revision === null;
  const reference = read.kind === "video_units";
  const pending = isShotDraftPending(draft);
  const value: Shot = draft ? { ...draft.original, ...draft.patch } : shot.row;
  const dirty = isDirty(draft);
  const patch = (fields: Shot) => {
    if (!readOnly && read.revision !== null) editShotDraft(target, shot.row, read.revision, fields);
  };
  const split = readOnly || pending || read.revision === null ? undefined : () => void splitShotDraft(target, value, read.revision!);

  return (
    <>
      <div className="relative min-h-0 flex-1 overflow-y-auto p-3">
        {outside && (
          <div role="status" data-testid="shot-filtered-out" className="mb-3 space-y-2 rounded-lg border border-border bg-muted/40 p-3 text-sm">
            <p>{t(visible.length ? "shots_filtered_out" : "shots_no_results")}</p>
            <div className="flex flex-wrap gap-2">
              {visible.length > 0 && (
                <Button size="sm" variant="outline"
                  onClick={() => go({ ...location, selection: { kind: "shot", shot_id: visible[0].id } })}>
                  {t("shots_locate_first")}
                </Button>
              )}
              <Button size="sm" onClick={() => updateView({ query: "", filter: "all", selecting: false, picked: [] })}>
                {t("shots_continue_edit", { id })}
              </Button>
            </div>
          </div>
        )}
        {!reference && <ShotMedia shot={shot} onView={() => updateView({ viewing: true })} />}
        {!reference && project?.content_mode !== "ad" && <ShotGridSplit key={`${target.project}:${target.episode}`} shot={shot} shots={read.shots} disabled={readOnly || pending} />}
        {draft?.notice && (
          <div role="alert" className="mb-3 space-y-2 rounded-lg border border-border bg-muted p-3 text-sm wrap-anywhere">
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
        {reference ? (
          <div className="space-y-4">
            <fieldset disabled={readOnly || draft?.saving === "split"} className="min-w-0">
              <ReferenceVideoCard
                key={shotDraftKey(target)}
                unit={{ unit_id: shot.id }}
                projectName={target.project}
                episode={target.episode}
                value={value.text ?? ""}
                onChange={(text) => patch({ text })}
                label={t("reference_editor_view_script")}
                dirty={dirty}
                saving={pending}
                beforePreview={() => saveShotDraft(target)}
              />
            </fieldset>
            <fieldset disabled={readOnly || pending} className="min-w-0">
              <ShotExcerpt value={value} patch={patch} />
            </fieldset>
          </div>
        ) : (
          <fieldset disabled={readOnly || pending} className="min-w-0">
            <ShotForm kind={read.kind} value={value} patch={patch} firstPart duration={false} />
          </fieldset>
        )}
      </div>
      <footer data-testid="shot-inspector-footer" className="shrink-0 space-y-3 border-t border-border p-3 text-sm">
        <fieldset disabled={readOnly || pending} className="min-w-0 space-y-3">
          <ShotDuration kind={read.kind} value={value} patch={patch} split={split} firstPart />
          <ShotModels shotId={shot.id} kind={read.kind} value={value} patch={patch} />
        </fieldset>
        {dirty && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="mr-auto text-xs text-muted-foreground">{t("common:unsaved_changes")}</span>
            <Button size="sm" variant="ghost" disabled={pending} onClick={() => discardShotDraft(target)}>{t("shots_discard")}</Button>
            <Button size="sm" disabled={readOnly || pending} onClick={() => void saveShotDraft(target)}>{t("common:save")}</Button>
          </div>
        )}
        <section aria-label={t(view.selecting ? "shots_only_this" : "shots_generate_group")} className="space-y-2">
          {(!reference || view.selecting) && <h3 className="text-xs font-medium text-muted-foreground">
            {t(view.selecting ? "shots_only_this" : "shots_generate_group")}
          </h3>}
          {!reference && <GenerateButton resource="storyboard" shot={shot} disabled={readOnly || pending} dirty={dirty} />}
          <GenerateButton resource={reference ? "reference_video" : "video"} shot={shot} disabled={readOnly || pending} dirty={dirty}
            snap={reference ? (duration_seconds) => patch({ duration_seconds }) : undefined} />
        </section>
      </footer>
    </>
  );
}

function ShotMedia({ shot, onView }: { shot: ShotFacts; onView: () => void }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const path = shot.thumbnail;
  if (!path) return null;
  return (
    <button type="button" onClick={onView} aria-label={t("shots_view", { id: shot.id })}
      className="group relative mb-3 flex aspect-video w-full items-center justify-center overflow-hidden rounded-lg bg-muted outline-none focus-visible:ring-3 focus-visible:ring-ring/50">
      <CrossfadeImage src={API.getFileUrl(location.project, path, fingerprint(path), { width: 640 })} alt="" className="object-contain" fallback={null} />
      <span className="glass-media absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs">
        <Expand aria-hidden className="size-3.5" />{t("shots_view_short")}
      </span>
    </button>
  );
}

function ShotModels({ shotId, kind, value, patch }: { shotId: string; kind: ShotTarget["kind"]; value: Shot; patch: (fields: Shot) => void }) {
  const { t } = useTranslation("dashboard");
  const options = useMediaModelOptions(shotId);
  const project = useStudioProject();
  if (!options) return null;
  const storyboard = kind !== "video_units" && project?.generation_mode !== "reference_video";
  // 未指定时只写「沿用项目设置」：实际模型取决于有无参考图、前镜等，由服务端按项目槽位解析，前端不推断。
  const chips = [
    ...(storyboard ? [{ field: "image_model", label: t("shots_image_model"), list: options.image_backends, Icon: ImageIcon }] : []),
    { field: "video_model", label: t("shots_video_model"), list: options.video_backends, Icon: Film },
  ] as const;
  return (
    <div className="grid gap-2">
      {chips.map(({ field, label, list, Icon }) => (
        <div key={field} className="flex min-w-0 items-center gap-2" title={label}>
          <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
          <ProviderModelSelect
            className="min-w-0 flex-1"
            aria-label={label}
            value={typeof value[field] === "string" ? (value[field]) : ""}
            options={list}
            providerNames={options.provider_names ?? {}}
            modelNames={options.model_names}
            allowDefault
            defaultLabel={t("shots_model_inherit")}
            placeholder={t("shots_model_inherit")}
            onChange={(next) => patch({ [field]: next || null })}
          />
        </div>
      ))}
    </div>
  );
}

function GenerateButton({ resource, shot, disabled, dirty, snap }: {
  resource: "storyboard" | "video" | "reference_video"; shot: ShotFacts; disabled: boolean; dirty: boolean; snap?: (seconds: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const project = location.project;
  const episode = location.episode;
  const action = resource === "reference_video" ? "video" : resource;
  const existing = action === "storyboard" ? !!shot.image : !!shot.video;
  const running = useActiveResourceIds(resource, project).has(shot.id);
  const [busy, setBusy] = useState(false);
  // 估算与提交共用这一份请求；换镜后键变化，旧镜的报价不会显示在新镜上。
  const selection = useMemo<GenerationEstimateRequest | null>(
    () => (episode === null || disabled || dirty ? null : { scope: "single", action, episode_id: episode, unit_ids: [shot.id], force: existing }),
    [action, disabled, dirty, episode, existing, shot.id],
  );
  const { request, state, tiers } = useShotEstimate(selection);
  const caps = useModelCapabilities({
    projectName: project,
    videoBackend: shot.row.video_model ?? null,
    enabled: resource === "video",
  });
  const estimate = state?.status === "ready" ? state.estimate : null;
  const skipped = estimate && estimate.targets.length === 0 ? estimate.skipped[0] : undefined;
  const needsModel =
    action === "video"
      ? caps.videoModelUnresolved || (!!skipped && NEEDS_VIDEO_MODEL.has(skipped.reason))
      : skipped?.reason === "image_default_model_not_set";
  const label = t(`shots_${action}_${existing ? "redo" : "new"}`);

  if (needsModel) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 text-sm font-medium">
          {action === "video" ? <Clapperboard aria-hidden className="size-4" /> : <ImageIcon aria-hidden className="size-4" />}
          {t(action === "video" ? "shots_needs_video_model" : "shots_needs_image_model")}
        </span>
        <Button size="sm" variant="outline" onClick={() => go({ ...location, view: "settings", settingsTab: "models" })}>
          <Settings2 aria-hidden />{t("shots_configure_model")}
        </Button>
      </div>
    );
  }

  const submit = async () => {
    if (!request || busy || isResourceBusy(resource, project, shot.id)) return;
    setBusy(true);
    const { pushToast } = useAppStore.getState();
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, request);
      const member = batch.members[0];
      const submitted = member?.receipt === "submitted" && !!member.task_id;
      pushToast(`${shot.id} · ${member ? memberReceiptText(member) : skipReasonText("reuse")}`, submitted ? "success" : "info");
    } catch (error) {
      pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const blocked = disabled || dirty || running || busy || !estimate?.targets.length;
  return (
    <div className="space-y-1">
      {tiers && !running && <ShotDurationConfirmation tiers={tiers} snap={snap} />}
      <Button
        variant={resource === "video" ? "outline" : "default"}
        className="h-auto min-h-8 w-full flex-wrap justify-between whitespace-normal"
        disabled={blocked}
        onClick={() => void submit()}
      >
        <span>{running ? t("shots_generating") : label}</span>
        {!running && state && state.status !== "failed" && (!skipped || skipped.request_duration_seconds) && (
          <span className="tabular-nums">{skipped ? quotedCostText(skipped) : estimateTotalText(state)}</span>
        )}
      </Button>
      {!running && state?.status === "failed" && <ShotEstimateFailure failure={state} />}
      {dirty && !disabled ? (
        <p className="text-xs text-muted-foreground">{t("shots_save_first")}</p>
      ) : skipped && !running && !skipped.request_duration_seconds ? (
        <p className="text-xs text-muted-foreground wrap-anywhere">{skipReasonText(skipped.reason)}</p>
      ) : null}
    </div>
  );
}
