import { useEffect, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import type { MaterialRecord } from "@/types/materials";
import { normalizeAssetName } from "@/utils/reference-mentions";
import type { Kind, Shot } from "../script/content";
import { PromptPreview } from "../shared/PromptPreview";
import { useStudio, useStudioProject } from "../studio-context";
import { RichPromptEditor } from "./RichPromptEditor";
import { ShotAssetRefsStrip } from "./ShotAssetRefsStrip";
import { useReferenceShots } from "./ShotReferencePicker";
import { PromptPreviewReferences } from "./ShotReferencePromptEditor";
import { changeShotAsset, deriveStoryboardReferenceSlots, mentionToText } from "./reference-slots";
import { useViewSources } from "./shot-views";

type Props = {
  kind: Kind;
  value: Shot;
  patch: (fields: Shot) => void;
  disabled: boolean;
};

export function StoryboardPromptField({ kind, value, patch, disabled, model, removed }: Props & {
  model?: ReturnType<typeof deriveStoryboardReferenceSlots>;
  removed?: ReadonlySet<string>;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const project = useStudioProject();
  const [query, setQuery] = useState<string | null>(null);
  const description = useId();
  const text = value.image_prompt ?? "";
  const { candidates, lookup, slotIndexByName, unboundMentions, unknownMentions } =
    model ?? deriveStoryboardReferenceSlots({ kind, value, project });
  const unknown = unknownMentions.filter(name => name !== normalizeAssetName(query ?? ""));
  const unbound = [...unboundMentions].filter(name => name !== normalizeAssetName(query ?? ""));
  return <div className="min-w-0">
    <RichPromptEditor value={text} onChange={next => patch({ image_prompt: next || null })}
      onSelectMention={(candidate, next) => patch({ image_prompt: next, ...changeShotAsset(kind, value, candidate, true) })}
      onActiveQueryChange={setQuery} lookup={lookup} candidates={candidates} slotIndexByName={slotIndexByName}
      unboundMentions={unboundMentions} enableMentions enableSpeech={false} projectName={location.project}
      placeholder={t("script_image_prompt")} ariaLabel={t("script_image_prompt")}
      ariaDescribedBy={unbound.length || unknown.length ? description : undefined}
      disabled={disabled} variant={model ? "well" : "inline"} compact />
    {(unbound.length > 0 || unknown.length > 0) && <div id={description} role="status" className="mt-1.5 flex flex-wrap gap-1 text-xs wrap-anywhere">
      {unbound.map(name => <div key={name} className="flex flex-wrap items-center gap-1 rounded-md border border-warn/30 bg-warn/5 px-2 py-1">
        <span className="text-warn">{t("shots_mention_unbound", { name })}</span>
        <Button variant="ghost" size="xs" disabled={disabled} onClick={() => patch(changeShotAsset(kind, value, { name, type: lookup[name] }, true))}>
          {t(removed?.has(name) ? "shots_mention_readd" : "shots_mention_add")}
        </Button>
        <Button variant="ghost" size="xs" disabled={disabled} onClick={() => patch({ image_prompt: mentionToText(text, name) })}>
          {t("shots_mention_plain")}
        </Button>
      </div>)}
      {unknown.map(name => <span key={name} className="rounded-sm border border-destructive/30 bg-destructive/10 px-2 py-0.5 text-destructive">
        {t("reference_editor_unknown_mention", { name })}
      </span>)}
    </div>}
  </div>;
}

function usePersistedMaterials(project: string, ids?: string[]) {
  const key = ids?.length ? ids.join("\0") : "";
  const [state, setState] = useState<{ key: string; items: MaterialRecord[] }>({ key: "", items: [] });
  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    const load = async () => {
      const remaining = new Set(key.split("\0"));
      const matches: MaterialRecord[] = [];
      for (let offset = 0; remaining.size; offset += 200) {
        const params = new URLSearchParams({ media_type: "image", limit: "200", offset: String(offset) });
        const page = await materialsApi.list(project, params, controller.signal);
        for (const item of page.items) if (remaining.delete(item.id)) matches.push(item);
        if (offset + page.items.length >= page.total) break;
      }
      if (!controller.signal.aborted) setState({ key, items: matches });
    };
    void load().catch(() => { if (!controller.signal.aborted) setState({ key, items: [] }); });
    return () => controller.abort();
  }, [project, key]);
  if (!key) return { materials: [] as MaterialRecord[], loading: false };
  return { materials: state.key === key ? state.items : [], loading: state.key !== key };
}

export function StoryboardImagePromptEditor({ id, file, dirty, beforePreview, extra, setExtra, ...props }: Props & {
  id: string;
  file: string;
  dirty: boolean;
  beforePreview: () => Promise<boolean>;
  extra: MaterialRecord[];
  setExtra: (items: MaterialRecord[]) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const project = useStudioProject();
  const { value, kind, disabled } = props;
  const [removed, setRemoved] = useState(new Set<string>());
  const sources = useViewSources(location.project, project?.characters);
  const linkedChoices = useReferenceShots(value.shot_reference?.episode ?? null);
  const linkedImage = linkedChoices?.find(shot => shot.id === value.shot_reference?.shot_id)?.image;
  const { materials, loading: materialsLoading } = usePersistedMaterials(
    location.project,
    value.extra_reference_materials as string[] | undefined,
  );
  const model = deriveStoryboardReferenceSlots({ kind, value, project, sources, linkedImage, materials, extra });
  return <div className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-1 text-sm font-medium">
      <span>{t("script_image_prompt")}</span>
      <PromptPreview title={t("script_image_prompt")} beforeOpen={dirty ? beforePreview : undefined} saveFirst={dirty} disabled={disabled}
        load={async signal => (await API.previewPrompt(location.project, file, id, { signal, extraRefMaterialIds: extra.map(item => item.id) })).storyboard_image}
        renderExtra={result => result.text && <PromptPreviewReferences projectName={location.project}
          references={result.references.map(ref => ({ name: ref.label, path: ref.path }))} />} />
    </div>
    <ShotAssetRefsStrip {...props} id={id} extra={extra} setExtra={setExtra} linkedChoices={linkedChoices}
      materialsLoading={materialsLoading} model={model}
      onRemove={name => setRemoved(previous => new Set(previous).add(normalizeAssetName(name)))} />
    <StoryboardPromptField {...props} model={model} removed={removed} />
  </div>;
}
