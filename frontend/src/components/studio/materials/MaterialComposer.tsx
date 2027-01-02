import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle, Cpu, Image, Ratio, Sparkles, Undo2, Video, Volume2, VolumeX, X } from "lucide-react";
import { API } from "@/api";
import { MobileSheet } from "@/components/studio/mobile/MobileSheet";
import { useIsMobile } from "@/hooks/useIsMobile";
import { materialsApi, materialUrl } from "@/api/materials";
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
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { defaultMediaModel, mediaModelLabel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudioStore } from "../studio-store";
import { StudioSelect } from "../shared/StudioSelect";
import { Textarea } from "@/components/ui/textarea";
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
    ? {
        kind: item.scope === "global" ? "global_material" : "material",
        material_id: item.id,
        label: item.name,
        role,
      }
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

function referenceId(ref: ReferenceInput) {
  return ref.material_id || (ref.kind === "global_material" || ref.kind === "material" ? ref.locator : null);
}

// Saved drafts only carry IDs. Share each page across missing references in the same scope.
function useReferencePreviews(
  project: string | undefined,
  refs: ReferenceInput[],
  picked: Record<string, string>,
) {
  const [resolved, resolve] = useState<Record<string, string>>({});
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const scopes = new Map<string | undefined, Set<string>>();
    for (const ref of refs) {
      const id = referenceId(ref);
      if (!id || picked[id]) continue;
      const scope = ref.kind === "global_material" ? undefined : project;
      const ids = scopes.get(scope) ?? new Set<string>();
      ids.add(id);
      scopes.set(scope, ids);
    }
    async function load(scope: string | undefined, ids: Set<string>) {
      let offset = 0;
      while (ids.size && !signal.aborted) {
        const query = new URLSearchParams({ media_type: "image", limit: "200", offset: String(offset) });
        const page = await materialsApi.list(scope, query, signal);
        if (signal.aborted || !page.items.length) return;
        const found: Record<string, string> = {};
        for (const item of page.items) {
          if (ids.delete(item.id)) found[item.id] = materialUrl(scope, item, 160);
        }
        if (Object.keys(found).length) resolve((prev) => ({ ...prev, ...found }));
        offset += page.items.length;
        if (offset >= page.total) return;
      }
    }
    for (const [scope, ids] of scopes) {
      void load(scope, ids).catch(() => {
        /* A missing preview must not block editing the draft. */
      });
    }
    return () => controller.abort();
  }, [project, refs, picked]);
  return (ref: ReferenceInput) => {
    const id = referenceId(ref);
    if (id) return picked[id] ?? resolved[id];
    if (!project || !ref.locator) return;
    return API.getFileUrl(project, ref.locator, null, { width: 160 });
  };
}

const DraftCacheContext = createContext<Map<string, Draft> | null>(null);

export function MaterialDraftCacheProvider({ children }: { children: ReactNode }) {
  const [cache] = useState(() => new Map<string, Draft>());
  return <DraftCacheContext.Provider value={cache}>{children}</DraftCacheContext.Provider>;
}

export function useComposer(project?: string) {
  const { t } = useTranslation("dashboard");
  const sessionDrafts = useContext(DraftCacheContext);
  const key = "arcreel.materials.v1." + (project ? "project." + project : "global");
  const [incoming] = useState(() => {
    const entry = useStudioStore.getState().materialDraft;
    return entry && entry.project === project ? entry : undefined;
  });
  const [draft, setDraftState] = useState(() => incoming?.draft ?? sessionDrafts?.get(key) ?? restore(key));
  const [expanded, setExpanded] = useState(!!incoming);
  const [needsModel, requireSelection] = useState(!!incoming && !incoming.draft.model);
  useEffect(() => {
    if (incoming && useStudioStore.getState().materialDraft === incoming)
      useStudioStore.setState({ materialDraft: undefined });
  }, [incoming]);
  const config = useMediaModelConfig("materials");
  const [busy, lock] = useState(false);
  const [failure, warn] = useState<{ draft: Draft; message: string }>();
  const error = failure?.draft === draft ? failure.message : "";
  const [undo, remember] = useState<Draft | undefined>(() => (incoming ? sessionDrafts?.get(key) ?? restore(key) : undefined));
  const pending = useRef(false);
  const reuseSeq = useRef(0);
  const cancelReuse = () => {
    reuseSeq.current += 1;
  };
  const set: typeof setDraftState = (update) => {
    reuseSeq.current += 1;
    setDraftState(update);
  };
  const retry = useRef<{ signature: string; id: string } | null>(null);
  const models = (mode: Draft["media_type"]) =>
    config?.options[mode === "image" ? "image_backends" : "video_backends"] ?? [];
  useEffect(() => {
    sessionDrafts?.set(key, draft);
    if (draft === incoming?.draft) return;
    const params = { ...draft, prompt: undefined, reference_inputs: undefined };
    try {
      localStorage.setItem(key, JSON.stringify(params));
    } catch {
      /* Storage may be disabled. */
    }
  }, [draft, key, incoming, sessionDrafts]);
  const [thumbnails, setThumbnails] = useState<Record<string, string>>({});
  function add(items: LibraryItem[], role = "reference_image") {
    setExpanded(true);
    setThumbnails((prev) => {
      const next = { ...prev };
      for (const item of items) {
        if ("id" in item) next[item.id] = materialUrl(project, item, 160);
      }
      return next;
    });
    set((prev) => {
      const base = role === "reference_image" ? prev : switchMode(prev, "video");
      const refs = base.reference_inputs.filter((r) => role === "reference_image" || r.role !== role);
      return { ...base, reference_inputs: [...refs, ...items.map((item) => reference(item, role))] };
    });
  }
  async function run(next: Draft, reuse = false, confirmed?: FreeGenerationEstimateResponse) {
    if (pending.current) return false;
    pending.current = true;
    const seq = reuse ? ++reuseSeq.current : reuseSeq.current;
    lock(true);
    warn(undefined);
    try {
      if (next.model && !models(next.media_type).includes(next.model))
        throw new Error(t("mat_unavailable"));
      const bound: Draft = !reuse && !next.model && confirmed?.model ? { ...next, model: confirmed.model } : next;
      const quote = await materialsApi.estimate(project, bound);
      if (
        (bound.model && quote.model !== bound.model) ||
        (bound.resolution && quote.resolved_params.resolution?.toLowerCase() !== bound.resolution.toLowerCase()) ||
        (bound.duration_seconds && quote.resolved_params.duration_seconds !== bound.duration_seconds) ||
        (bound.generate_audio !== undefined && quote.resolved_params.generate_audio !== bound.generate_audio) ||
        (confirmed &&
          (quote.model !== confirmed.model ||
            quote.billing_mode !== confirmed.billing_mode ||
            quote.estimated_cost !== confirmed.estimated_cost ||
            quote.currency !== confirmed.currency ||
            quote.resolved_params.resolution?.toLowerCase() !== confirmed.resolved_params.resolution?.toLowerCase() ||
            quote.resolved_params.duration_seconds !== confirmed.resolved_params.duration_seconds ||
            quote.resolved_params.generate_audio !== confirmed.resolved_params.generate_audio))
      )
        throw new Error(t("mat_incompatible"));
      if (reuse) {
        if (seq !== reuseSeq.current) return false;
        requireSelection(false);
        remember(draft);
        setDraftState(next);
        setExpanded(true);
      } else {
        const submitPayload: Draft = bound.model ? bound : { ...bound, model: quote.model };
        const signature = JSON.stringify(submitPayload);
        // getRandomValues also works on self-hosted HTTP origins.
        if (retry.current?.signature !== signature) {
          retry.current = { signature, id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") };
        }
        await materialsApi.generate(project, { ...submitPayload, client_request_id: retry.current.id });
        retry.current = null;
        void useTasksStore.getState().refreshTasks();
        useAppStore.getState().pushToast(t("mat_queued"), "success");
      }
      return true;
    } catch (e) {
      if (!reuse || seq === reuseSeq.current) {
        warn({ draft, message: errMsg(e) });
        useAppStore.getState().pushToast(errMsg(e), "error");
      }
      return false;
    } finally {
      pending.current = false;
      lock(false);
    }
  }
  function repeat(item: MaterialRecord, reuse = false) {
    const p = item.generation_params;
    if (!p?.model || !item.prompt || item.media_type === "audio") return Promise.resolve(false);
    if (!reuse) setExpanded(true);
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
  return {
    project,
    thumbnails,
    expanded,
    setExpanded,
    draft,
    set,
    config,
    models,
    add,
    repeat,
    cancelReuse,
    run,
    busy,
    error,
    undo,
    remember,
    needsModel,
    requireSelection,
  };
}

export function MaterialComposer({ composer }: { composer: ReturnType<typeof useComposer> }) {
  const mobile = useIsMobile();
  const { expanded, setExpanded } = composer;
  const { t, i18n } = useTranslation("dashboard");
  const {
    project,
    draft,
    set,
    config,
    models,
    run,
    busy,
    error,
    add,
    undo,
    remember,
    needsModel,
    requireSelection,
  } = composer;
  const data = useProjectsStore((s) =>
    project && s.currentProjectName === project ? s.currentProjectData : null,
  );
  const { providers, customProviders } = useProviderCatalog(i18n.language);
  const video = draft.media_type === "video";
  const refs = draft.reference_inputs;
  const preview = useReferencePreviews(project, refs, composer.thumbnails);
  const referenceRoute = refs.some((r) => r.role === "reference_image");
  const model =
    draft.model || defaultMediaModel(draft.media_type, data, config?.settings, referenceRoute, !!refs.length);
  const options = models(draft.media_type);
  const missing = config !== undefined && !!draft.model && !options.includes(draft.model);
  // Historical drafts carry an explicit model. Preserve server validation of their saved parameters.
  const canEstimate = !needsModel && !!model && (!!draft.model || options.length > 0);
  const hint =
    config === undefined || canEstimate || missing
      ? ""
      : !options.length
        ? t(video ? "mat_configure_video" : "mat_configure_image")
        : t("mat_select_model");
  const caps = useModelCapabilities({
    projectName: project,
    videoBackend: model,
    videoResolution: draft.resolution,
    usesReferenceImages: referenceRoute,
    usesEndFrame: refs.some((r) => r.role === "end_frame"),
    enabled: video && canEstimate && !missing,
  });
  const [result, quote] = useState<{
    draft: Draft;
    model: string;
    value?: FreeGenerationEstimateResponse;
    error?: string;
  }>();
  useEffect(() => {
    if (!draft.prompt.trim() || !canEstimate) return;
    let live = true;
    const timer = setTimeout(() => {
      void materialsApi.estimate(project, draft).then(
        (value) => {
          if (live) quote({ draft, model, value });
        },
        (e: unknown) => {
          if (live) quote({ draft, model, error: errMsg(e) });
        },
      );
    }, 300);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [draft, project, canEstimate, model]);
  const current = canEstimate && result?.draft === draft && result.model === model ? result : null;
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
  const invalidResolution =
    !!draft.resolution &&
    resolutions.length > 0 &&
    !resolutions.some((r) => r.toLowerCase() === draft.resolution?.toLowerCase());
  const incompatible =
    !!estimate &&
    ((draft.model && draft.model !== estimate.model) ||
      (draft.duration_seconds != null && draft.duration_seconds !== estimate.resolved_params.duration_seconds) ||
      (draft.generate_audio != null && draft.generate_audio !== estimate.resolved_params.generate_audio) ||
      (draft.resolution && draft.resolution.toLowerCase() !== estimate.resolved_params.resolution?.toLowerCase()));
  const patch = (fields: Partial<Draft>) => set({ ...draft, ...fields });
  const sound =
    draft.generate_audio ??
    estimate?.resolved_params.generate_audio ??
    config?.settings.video_generate_audio ??
    false;
  const ready = !!draft.prompt.trim() && !busy && !missing && !incompatible && !invalidResolution && !!estimate;
  const warning =
    current?.error ||
    (missing ? t("mat_unavailable") : incompatible || invalidResolution ? t("mat_incompatible") : error);
  const dock = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = dock.current;
    const library = node?.parentElement;
    if (!node || !library) return;
    const measure = () => library.style.setProperty("--dock-height", node.offsetHeight + "px");
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    measure();
    return () => {
      observer.disconnect();
      library.style.removeProperty("--dock-height");
    };
  }, []);
  const defaultLabel = project ? t("shots_model_inherit") : t("mat_system_default");
  const displayModel = (id: string) => mediaModelLabel(id, config?.options);
  const size = resolutions.find((v) => v.toLowerCase() === draft.resolution?.toLowerCase());
  const form = (
      <fieldset
        disabled={busy}
        className="mat-composer glass-surface pointer-events-auto mx-auto md:max-h-[46dvh] w-full max-md:shrink-0 max-md:[&_button]:min-h-10 max-w-4xl min-w-0 space-y-2 overflow-y-auto rounded-[1.5rem] p-3 text-sm ring-1 ring-black/[0.08] shadow-[0_14px_38px_-12px_rgba(15,23,42,0.18),0_2px_8px_-2px_rgba(15,23,42,0.08)] focus-within:ring-(--sg-brand-line) dark:ring-white/[0.11] dark:shadow-(--sg-shadow-lift)"
      >
        {(refs.length > 0 || undo) && (
          <div className="flex items-center gap-2 overflow-x-auto p-1">
            {refs.map((r, i) => {
              const slot = r.role || r.kind;
              const role = t(
                slot === "start_frame" || slot === "end_frame" ? "mat_" + slot : "mat_reference_short",
              );
              const description = [role, r.label || i + 1].join(" · ");
              return (
                <Button
                  key={i}
                  size="sm"
                  variant="secondary"
                  className="h-10 gap-2 rounded-xl pr-2 pl-1"
                  aria-label={t("mat_remove_reference") + " · " + description}
                  title={description}
                  onClick={() => patch({ reference_inputs: refs.filter((_, j) => j !== i) })}
                >
                  <ReferenceThumbnail url={preview(r)} />
                  {role}
                  <X />
                </Button>
              );
            })}
            {undo && (
              <Button
                className="ml-auto rounded-full"
                size="sm"
                variant="ghost"
                onClick={() => {
                  requireSelection(false);
                  set(undo);
                  remember(undefined);
                }}
              >
                <Undo2 />
                {t("mat_undo")}
              </Button>
            )}
          </div>
        )}
        <Textarea
          variant="plain"
          rows={2}
          aria-label={t("mat_prompt")}
          placeholder={t("mat_prompt")}
          className="block max-h-[18dvh] min-h-14 border-0 bg-transparent px-2 py-1.5 text-[15px] max-md:text-base leading-relaxed placeholder:text-muted-foreground/70 focus-visible:ring-0"
          value={draft.prompt}
          onChange={(e) => patch({ prompt: e.target.value })}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (ready && !e.repeat) void run(draft, false, estimate);
            }
          }}
        />
        <div className="flex flex-wrap items-center gap-1.5">
          <SegmentedControl
            className="shot-seg"
            label={t("mat_generate")}
            value={draft.media_type}
            options={[
              { value: "image", label: t("mat_image"), badge: <Image aria-hidden className="size-3.5" /> },
              { value: "video", label: t("mat_video"), badge: <Video aria-hidden className="size-3.5" /> },
            ]}
            onChange={(v) => set(switchMode(draft, v))}
          />
          {(video ? ["start_frame", "end_frame", "reference_image"] : ["reference_image"]).map((role) => (
            <PickerButton
              compact
              key={role}
              projectName={project}
              purpose="reference_image"
              multiple={role === "reference_image"}
              label={t("mat_" + role)}
              onPick={(items) => add(items, role)}
            />
          ))}
          <StudioSelect
            label={t("mat_model")}
            className="max-w-44"
            icon={<Cpu aria-hidden />}
            value={needsModel ? "?" : (draft.model ?? "")}
            onChange={(v) => {
              requireSelection(false);
              patch({
                model: v || undefined,
                resolution: undefined,
                duration_seconds: undefined,
                generate_audio: undefined,
              });
            }}
            options={[
              ...(needsModel ? [{ value: "?", label: t("candidate_missing"), disabled: true }] : []),
              {
                value: "",
                label: [defaultLabel, !draft.model && selected && displayModel(selected)]
                  .filter(Boolean)
                  .join(" · "),
              },
              ...(missing && draft.model ? [{ value: draft.model, label: displayModel(draft.model) }] : []),
              ...options.map((value) => ({ value, label: displayModel(value) })),
            ]}
          />
          <StudioSelect
            label={t("mat_ratio")}
            icon={<Ratio aria-hidden />}
            value={draft.aspect_ratio}
            options={[...new Set(["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", draft.aspect_ratio])].map(
              (value) => ({ value, label: value }),
            )}
            onChange={(aspect_ratio) => patch({ aspect_ratio })}
          />
          {invalidResolution && (
            <Button
              size="sm"
              variant="destructive"
              className="rounded-full"
              onClick={() => patch({ resolution: undefined, duration_seconds: undefined })}
            >
              {draft.resolution}
              <X />
            </Button>
          )}
          {resolutions.length > 1 ? (
            <StudioSelect
              label={t("mat_resolution")}
              value={size ?? ""}
              options={[
                { value: "", label: estimate?.resolved_params.resolution ?? t("mat_resolution") },
                ...resolutions.map((value) => ({ value, label: value })),
              ]}
              onChange={(v) => patch({ resolution: v || undefined, duration_seconds: undefined })}
            />
          ) : (
            (resolutions[0] || estimate?.resolved_params.resolution) && (
              <span className="rounded-full bg-muted/70 px-3 py-2 text-xs text-muted-foreground">
                {resolutions[0] ?? estimate?.resolved_params.resolution}
              </span>
            )
          )}
          {video && durations.length > 0 && (
            <StudioSelect
              label={t("mat_duration")}
              value={String(draft.duration_seconds ?? "")}
              options={[
                { value: "", label: t("mat_duration") },
                ...durations.map((v) => ({ value: String(v), label: v + "s" })),
              ]}
              onChange={(v) => patch({ duration_seconds: Number(v) || undefined })}
            />
          )}
          {video && audio === "controllable" && (
            <Button
              variant="ghost"
              className="rounded-full bg-muted/70 text-xs aria-pressed:bg-primary/10 aria-pressed:text-primary"
              aria-pressed={sound}
              onClick={() => patch({ generate_audio: !sound })}
            >
              {sound ? <Volume2 /> : <VolumeX />}
              {t("mat_sound")}
            </Button>
          )}
          <StudioSelect
            label={t("mat_count")}
            value={String(draft.count)}
            options={[1, 2, 3, 4, 5, 6, 7, 8].map((n) => ({ value: String(n), label: "×" + n }))}
            onChange={(v) => patch({ count: Number(v) })}
          />
          <div className="ml-auto">
            <Button
              className="rounded-full px-4"
              aria-keyshortcuts="Meta+Enter Control+Enter"
              disabled={!ready}
              onClick={(e) => {
                if (e.detail < 2) void run(draft, false, estimate);
              }}
            >
              <Sparkles />
              {t("mat_generate")}
            </Button>
          </div>
        </div>
        <div className="min-h-4 px-2 text-xs leading-4 text-muted-foreground">
          {warning ? (
            <p role="alert" className="flex items-start gap-1.5 wrap-anywhere text-destructive">
              <AlertCircle className="size-4 shrink-0" />
              {warning}
            </p>
          ) : (
            <output className="block tabular-nums">
              {hint ||
                (estimate && (
                  <>
                    {t("mat_calls", { n: estimate.total_calls })}
                    {estimate.billing_mode === "subscription"
                      ? " · " + t("usage_cost_subscription_included")
                      : estimate.estimated_cost != null && estimate.currency &&
                        " · " + formatCurrencyAmount(estimate.currency, Number(estimate.estimated_cost), {
                          maximumFractionDigits: 6,
                        })}
                  </>
                ))}
            </output>
          )}
        </div>
      </fieldset>
  );
  return (
    <div
      ref={dock}
      className="pointer-events-none absolute inset-x-0 bottom-0 bg-linear-to-t from-background/90 via-background/40 to-transparent px-3 pt-3 pb-4"
    >
      {mobile ? (
        <>
          <Button variant="ghost" aria-haspopup="dialog" aria-expanded={expanded}
            className="mat-composer glass-surface pointer-events-auto mx-auto flex h-12 w-full max-w-md gap-3 rounded-full px-4 shadow-overlay"
            onClick={() => setExpanded(true)}>
            <span className="min-w-0 flex-1 truncate text-left text-muted-foreground">{draft.prompt || t("mat_prompt")}</span>
            {refs.length > 0 && <span className="rounded-full bg-primary/10 px-2 text-primary tabular-nums">
              <span className="sr-only">{t("mat_reference_short")}</span>{refs.length}
            </span>}
            <span className="flex items-center gap-1.5 text-primary"><Sparkles />{t("mat_generate")}</span>
          </Button>
          <MobileSheet side="bottom" height="tall" scrollable open={expanded}
            onOpenChange={setExpanded} aria-label={t("mat_generate")}>
            <Button variant="ghost" size="icon" className="absolute top-0 right-3 size-11"
              aria-label={t("common:close")} onClick={() => setExpanded(false)}><X /></Button>
            {form}
          </MobileSheet>
        </>
      ) : form}
    </div>
  );
}

function ReferenceThumbnail({ url }: { url?: string }) {
  const [failed, fail] = useState<string>();
  return url && failed !== url ? (
    <img className="surface-media size-8 rounded-lg object-cover" src={url} alt="" onError={() => fail(url)} />
  ) : (
    <Image aria-hidden className="size-5" />
  );
}
