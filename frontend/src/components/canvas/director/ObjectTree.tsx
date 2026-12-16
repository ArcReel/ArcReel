import { Box, Eye, EyeOff, Plus, UserRound } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { ThumbnailPreviewGroup } from "@/components/shared/media/ThumbnailPreview";
import { useProjectsStore } from "@/stores/projects-store";
import { resolveCharacterForm } from "@/utils/reference-mentions";
import type { DirectorScene } from "@/types/director";
import { RefThumbnail } from "../timeline/RefThumbnail";
import { proxyLabel } from "./display-labels";
import { addActor } from "./scene-model";
import { addProp, arrange, layouts, props as propKinds } from "./layout-presets";

export interface ShotAssets {
  projectName: string;
  sceneNames: string[];
  propNames: string[];
}

export function ObjectTree({ scene, selected, edit, select, assets, references }: {
  scene: DirectorScene; selected: string | null; edit: (scene: DirectorScene) => void;
  select: (id: string) => void; assets: string[]; references: ShotAssets;
}) {
  const { t } = useTranslation("dashboard");
  const project = useProjectsStore((s) => s.currentProjectData);
  const { projectName, sceneNames, propNames } = references;
  const append = (next: DirectorScene) => {
    edit(next);
    select(next.objects[scene.objects.length].id);
  };
  const items = [
    ...assets.map((name) => ({ kind: "character" as const, name, asset: resolveCharacterForm(project?.characters ?? {}, name)?.asset })),
    ...sceneNames.map((name) => ({ kind: "scene" as const, name, asset: project?.scenes?.[name] })),
    ...propNames.map((name) => ({ kind: "prop" as const, name, asset: project?.props?.[name] })),
  ];
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap gap-1">
        {layouts.map((layout) => (
          <Button key={layout} variant="outline" size="xs" onClick={() => edit(arrange(scene, layout))}>
            {t(`director_${layout}`)}
          </Button>
        ))}
      </div>
      {items.length > 0 && (
        <section className="grid gap-2">
          <h3 className="text-sm font-medium">{t("eyebrow_segment_refs")}</h3>
          <ThumbnailPreviewGroup>
            {items.map(({ kind, name, asset }) => {
              const actor = scene.objects.find((o) => o.kind === "actor" && o.asset?.name === name);
              return (
                <div key={`${kind}:${name}`} className="flex min-w-0 items-center gap-2">
                  <RefThumbnail kind={kind} name={name} asset={asset} projectName={projectName} />
                  <span className="min-w-0 flex-1 truncate" title={name}>{name}</span>
                  {kind === "character" && (
                    <Button size="icon-xs" variant="ghost" aria-label={`${actor ? t("director_select") : t("common:add")} ${name}`}
                      onClick={() => actor ? select(actor.id) : append(addActor(scene, name))}>
                      {actor ? <UserRound /> : <Plus />}
                    </Button>
                  )}
                </div>
              );
            })}
          </ThumbnailPreviewGroup>
        </section>
      )}
      <section className="grid min-w-0 gap-1">
        <h3 className="mb-1 text-sm font-medium">{t("director_objects")} · {scene.objects.length}</h3>
        {scene.objects.map((o, i) => {
          const label = o.name ?? o.asset?.name ?? t(`director_${o.kind}`);
          return (
            <div key={o.id} className="flex min-w-0 items-center gap-1">
              <Button size="sm" variant={o.id === selected ? "secondary" : "ghost"}
                className="min-w-0 flex-1 justify-start" aria-pressed={o.id === selected}
                onClick={() => select(o.id)}>
                {o.kind === "actor" ? <UserRound /> : <Box />}
                <span className="truncate" title={label}>{i + 1} · {label}</span>
                {o.kind === "actor" && <svg aria-label={proxyLabel(t, o.proxy)} viewBox="0 0 12 12" role="img">
                  <circle cx="6" cy="6" r="5" fill={o.proxy} stroke="currentColor" />
                </svg>}
              </Button>
              <Button size="icon-xs" variant="ghost" aria-label={`${o.hidden ? t("director_show") : t("director_hide")} ${label}`}
                onClick={() => edit({ ...scene, objects: scene.objects.map((item) =>
                  item.id === o.id ? { ...o, hidden: !o.hidden } : item) })}>
                {o.hidden ? <EyeOff /> : <Eye />}
              </Button>
            </div>
          );
        })}
      </section>
      <div className="flex flex-wrap gap-1 border-t pt-3">
        <Button size="xs" variant="outline" onClick={() => append(addActor(scene))}>
          <Plus />{t("director_actor")}
        </Button>
        {propKinds.map((kind) => (
          <Button key={kind} size="xs" variant="outline" onClick={() => append(addProp(scene, kind, t(`director_${kind}`)))}>
            {t(`director_${kind}`)}
          </Button>
        ))}
      </div>
    </div>
  );
}
