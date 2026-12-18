import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useProviderCatalog } from "@/hooks/useProviderCatalog";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import type {
  FreeGenerationEstimateRequest as Draft,
  FreeGenerationEstimateResponse,
  LibraryItem,
  MaterialRecord,
  ReferenceInput,
} from "@/types/materials";
import { lookupResolutions, lookupVideoAudioControl } from "@/utils/providers/provider-models";
import { errMsg } from "@/utils/async";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudioStore } from "../studio-store";
import { control } from "./Gallery";
import { PickerButton } from "./MaterialPickerDialog";

const initial: Draft = { media_type: "image", aspect_ratio: "16:9", count: 1, prompt: "", reference_inputs: [] };
function restore(key: string): Draft {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? "null") as Partial<Draft> | null;
    return { ...initial, ...saved, prompt: "", reference_inputs: [] };
  } catch {
    return initial;
  }
}
function reference(item: LibraryItem, role: string): ReferenceInput {
  return "id" in item
    ? { kind: item.scope === "global" ? "global_material" : "material", material_id: item.id, label: item.name, role }
    : { kind: "project_path", locator: item.relative_path, label: item.name, role };
}
function switchMode(draft: Draft, media_type: Draft["media_type"]): Draft {
  return media_type === draft.media_type
    ? draft
    : {
        ...initial,
        media_type,
        count: draft.count,
        prompt: draft.prompt,
        aspect_ratio: draft.aspect_ratio,
        reference_inputs: draft.reference_inputs.map((ref) => ({ ...ref, role: "reference_image" })),
      };
}

export function useComposer(project?: string) {
  const { t } = useTranslation("dashboard");
  const key = "arcreel.materials.v1." + (project ? "project." + project : "global");
  const [incoming] = useState(() => {
    const entry = useStudioStore.getState().materialDraft;
    return entry && entry.project === project ? entry : undefined;
  });
  const [draft, set] = useState(() => incoming?.draft ?? restore(key));
  const [needsModel, requireSelection] = useState(!!incoming && !incoming.draft.model);
  useEffect(() => {
    if (incoming && useStudioStore.getState().materialDraft === incoming) useStudioStore.setState({ materialDraft: undefined });
  }, [incoming]);
  const config = useMediaModelConfig("materials");
  const [busy, lock] = useState(false);
  const [failure, warn] = useState<{ draft: Draft; message: string }>();
  const error = failure?.draft === draft ? failure.message : "";
  const [undo, remember] = useState<Draft | undefined>(() => incoming ? restore(key) : undefined);
  const pending = useRef(false);
  const retry = useRef<{ signature: string; id: string } | null>(null);
  const models = (mode: Draft["media_type"]) =>
    config?.options[mode === "image" ? "image_backends" : "video_backends"] ?? [];
  useEffect(() => {
    if (draft === incoming?.draft) return;
    const params = { ...draft, prompt: undefined, reference_inputs: undefined };
    try {
      localStorage.setItem(key, JSON.stringify(params));
    } catch {
      /* Storage may be disabled. */
    }
  }, [draft, key, incoming]);
  function add(items: LibraryItem[], role = "reference_image") {
    set((prev) => {
      const base = role === "reference_image" ? prev : switchMode(prev, "video");
      const refs = base.reference_inputs.filter((r) => role === "reference_image" || r.role !== role);
      return { ...base, reference_inputs: [...refs, ...items.map((item) => reference(item, role))] };
    });
  }
  async function run(next: Draft, reuse = false) {
    if (pending.current) return false;
    pending.current = true;
    lock(true);
    warn(undefined);
    try {
      if (next.model && !models(next.media_type).includes(next.model))
        throw new Error(t("mat_unavailable") + " · " + next.model);
      const quote = await materialsApi.estimate(project, next);
      if (
        (next.model && quote.model !== next.model) ||
        (next.resolution && quote.resolved_params.resolution?.toLowerCase() !== next.resolution.toLowerCase()) ||
        (next.duration_seconds && quote.resolved_params.duration_seconds !== next.duration_seconds) ||
        (next.generate_audio !== undefined && quote.resolved_params.generate_audio !== next.generate_audio)
      )
        throw new Error(t("mat_incompatible") + " · " + quote.model);
      if (reuse) {
        requireSelection(false);
        remember(draft);
        set(next);
      } else {
        const signature = JSON.stringify(next);
        // getRandomValues also works on self-hosted HTTP origins.
        if (retry.current?.signature !== signature) {
          retry.current = { signature, id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") };
        }
        await materialsApi.generate(project, { ...next, client_request_id: retry.current.id });
        retry.current = null;
        void useTasksStore.getState().refreshTasks();
        useAppStore.getState().pushToast(t("mat_queued"), "success");
      }
      return true;
    } catch (e) {
      warn({ draft, message: errMsg(e) });
      useAppStore.getState().pushToast(errMsg(e), "error");
      return false;
    } finally {
      pending.current = false;
      lock(false);
    }
  }
  function repeat(item: MaterialRecord, reuse = false) {
    const p = item.generation_params;
    if (!p?.model || !item.prompt || item.media_type === "audio") return Promise.resolve(false);
    return run(
      {
        media_type: item.media_type,
        model: p.model,
        prompt: item.prompt,
        aspect_ratio: p.aspect_ratio ?? "16:9",
        count: p.count ?? 1,
        resolution: p.resolution ?? undefined,
        duration_seconds: p.duration_seconds ?? undefined,
        generate_audio: p.generate_audio ?? undefined,
        reference_inputs: p.references ?? [],
      },
      reuse,
    );
  }
  return { project, draft, set, config, models, add, repeat, run, busy, error, undo, remember, needsModel, requireSelection };
}

export function MaterialComposer({ composer }: { composer: ReturnType<typeof useComposer> }) {
  const { t, i18n } = useTranslation("dashboard");
  const { project, draft, set, config, models, run, busy, error, add, undo, remember, needsModel, requireSelection } = composer;
  const data = useProjectsStore((s) => (project && s.currentProjectName === project ? s.currentProjectData : null));
  const { providers, customProviders } = useProviderCatalog(i18n.language);
  const video = draft.media_type === "video";
  const refs = draft.reference_inputs;
  const referenceRoute = refs.some((r) => r.role === "reference_image");
  const model =
    draft.model || defaultMediaModel(draft.media_type, data, config?.settings, referenceRoute, !!refs.length);
  const caps = useModelCapabilities({
    projectName: project,
    videoBackend: model,
    videoResolution: draft.resolution,
    usesReferenceImages: referenceRoute,
    usesEndFrame: refs.some((r) => r.role === "end_frame"),
    enabled: video,
  });
  const [result, quote] = useState<{ draft: Draft; value?: FreeGenerationEstimateResponse; error?: string }>();
  useEffect(() => {
    if (!draft.prompt.trim() || needsModel) return;
    let live = true;
    const timer = setTimeout(() => {
      void materialsApi.estimate(project, draft).then(
        (value) => {
          if (live) quote({ draft, value });
        },
        (e: unknown) => {
          if (live) quote({ draft, error: errMsg(e) });
        },
      );
    }, 300);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [draft, project, needsModel]);
  const current = result?.draft === draft ? result : null;
  const estimate = current?.value;
  const selected = draft.model || estimate?.model || model;
  const resolutions = [
    ...new Set(
      estimate?.capabilities.resolutions.length
        ? estimate.capabilities.resolutions
        : lookupResolutions(providers, selected, customProviders).options,
    ),
  ];
  const durations = caps.supportedDurations ?? estimate?.capabilities.durations ?? caps.rawDurations ?? [];
  const audio = lookupVideoAudioControl(providers, selected, referenceRoute ? "r2v" : "i2v", customProviders);
  const options = models(draft.media_type);
  const invalidResolution =
    !!draft.resolution &&
    resolutions.length > 0 &&
    !resolutions.some((r) => r.toLowerCase() === draft.resolution?.toLowerCase());
  const missing = config !== undefined && !!draft.model && !options.includes(draft.model);
  const incompatible = !!estimate && ((draft.model && draft.model !== estimate.model) ||
    (draft.duration_seconds != null && draft.duration_seconds !== estimate.resolved_params.duration_seconds) ||
    (draft.generate_audio != null && draft.generate_audio !== estimate.resolved_params.generate_audio) ||
    (draft.resolution && draft.resolution.toLowerCase() !== estimate.resolved_params.resolution?.toLowerCase()));
  const patch = (fields: Partial<Draft>) => set({ ...draft, ...fields });
  return (
    <fieldset
      disabled={busy}
      className="glass-surface mx-2 mb-2 max-h-[46dvh] min-w-0 shrink-0 space-y-2 overflow-y-auto rounded-2xl border p-3 text-sm shadow-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <SegmentedControl
          label={t("mat_type")}
          value={draft.media_type}
          options={[
            { value: "image", label: t("mat_image") },
            { value: "video", label: t("mat_video") },
          ]}
          onChange={(v) => set(switchMode(draft, v))}
        />
        {(video ? (["start_frame", "end_frame", "reference_image"] as const) : (["reference_image"] as const)).map(
          (role) => (
            <PickerButton
              key={role}
              projectName={project}
              purpose="reference_image"
              multiple={role === "reference_image"}
              label={t("mat_" + role)}
              onPick={(items) => add(items, role)}
            />
          ),
        )}
        {refs.map((r, i) => (
          <Button
            key={i}
            size="sm"
            variant="secondary"
            className="max-w-56"
            onClick={() => patch({ reference_inputs: refs.filter((_, j) => j !== i) })}
          >
            <span className="truncate">
              {t("mat_" + (r.role ?? "reference_image"))} · {r.label || r.material_id || r.locator}
            </span>{" "}
            ×
          </Button>
        ))}
        {undo && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              requireSelection(false);
              set(undo);
              remember(undefined);
            }}
          >
            {t("mat_undo")}
          </Button>
        )}
      </div>
      <textarea
        aria-label={t("mat_prompt")}
        placeholder={t("mat_prompt")}
        rows={2}
        className="block w-full resize-y rounded-lg bg-muted/60 p-2 focus-visible:ring-2 focus-visible:ring-ring"
        value={draft.prompt}
        onChange={(e) => patch({ prompt: e.target.value })}
      />
      <div className="flex flex-wrap items-center gap-2">
        <select
          className={control + " max-w-56"}
          aria-label={t("mat_model")}
          value={needsModel ? "?" : draft.model ?? ""}
          onChange={(e) => {
            requireSelection(false);
            patch({
              model: e.target.value || undefined,
              resolution: undefined,
              duration_seconds: undefined,
              generate_audio: undefined,
            });
          }}
        >
          {needsModel && <option value="?" disabled>{t("candidate_missing")}</option>}
          <option value="">
            {[project ? t("shots_model_inherit") : t("mat_system_default"), draft.model ? t("mat_model") : selected]
              .filter(Boolean)
              .join(" · ")}
          </option>
          {missing && <option value={draft.model}>{draft.model}</option>}
          {options.map((v) => (
            <option key={v} value={v}>
              {config?.options.model_names?.[v] ?? v}
            </option>
          ))}
        </select>
        <select
          className={control}
          aria-label={t("mat_ratio")}
          value={draft.aspect_ratio}
          onChange={(e) => patch({ aspect_ratio: e.target.value })}
        >
          {[...new Set(["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", draft.aspect_ratio])].map((v) => (
            <option key={v}>{v}</option>
          ))}
        </select>
        {invalidResolution && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => patch({ resolution: undefined, duration_seconds: undefined })}
          >
            {draft.resolution} ×
          </Button>
        )}
        {resolutions.length > 1 ? (
          <select
            className={control}
            aria-label={t("mat_resolution")}
            value={draft.resolution ?? ""}
            onChange={(e) => patch({ resolution: e.target.value || undefined, duration_seconds: undefined })}
          >
            <option value="">{estimate?.resolved_params.resolution ?? t("mat_resolution")}</option>
            {resolutions.map((v) => (
              <option key={v}>{v}</option>
            ))}
          </select>
        ) : (
          <span>{resolutions[0] ?? estimate?.resolved_params.resolution}</span>
        )}
        {video && durations.length > 0 && (
          <select
            className={control}
            aria-label={t("mat_duration")}
            value={draft.duration_seconds ?? ""}
            onChange={(e) => patch({ duration_seconds: Number(e.target.value) || undefined })}
          >
            <option value="">{t("mat_duration")}</option>
            {durations.map((v) => (
              <option key={v} value={v}>
                {v}s
              </option>
            ))}
          </select>
        )}
        {video && audio === "controllable" && (
          <label>
            <input
              type="checkbox"
              checked={
                draft.generate_audio ??
                estimate?.resolved_params.generate_audio ??
                config?.settings.video_generate_audio ??
                false
              }
              onChange={(e) => patch({ generate_audio: e.target.checked })}
            />{" "}
            {t("mat_sound")}
          </label>
        )}
        <select
          className={control}
          aria-label={t("mat_count")}
          value={draft.count}
          onChange={(e) => patch({ count: Number(e.target.value) })}
        >
          {[1, 2, 3, 4, 5, 6, 7, 8].map((v) => (
            <option key={v} value={v}>
              × {v}
            </option>
          ))}
        </select>
        {estimate && (
          <output className="rounded-full bg-muted px-3 py-1 text-xs tabular-nums">
            {estimate.target_count} × {estimate.count_per_target} = {estimate.total_calls} ·{" "}
            {estimate.estimated_cost ?? "—"} {estimate.currency}
          </output>
        )}
        <Button
          className="ml-auto"
          disabled={!draft.prompt.trim() || needsModel || missing || !!incompatible || invalidResolution || !estimate}
          onClick={(e) => {
            if (e.detail < 2) void run(draft);
          }}
        >
          {t("mat_generate")}
        </Button>
      </div>
      {(error || current?.error || missing || incompatible) && (
        <p role="alert" className="text-destructive">
          {current?.error || (missing ? t("mat_unavailable") : incompatible ? t("mat_incompatible") : error)}
        </p>
      )}
    </fieldset>
  );
}
