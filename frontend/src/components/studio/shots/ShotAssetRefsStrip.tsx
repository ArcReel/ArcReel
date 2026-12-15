import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Plus } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import { characterReferenceForms, normalizeAssetName } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { shotAssetFields, type Kind, type Shot } from "../script/content";
import { NamesInput } from "../script/ShotForm";

export function ShotAssetRefsStrip({ kind, value, patch, disabled }: {
  kind: Kind; value: Shot; patch: (next: Shot) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location, openFocus } = useStudio();
  const project = useStudioProject();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const [query, setQuery] = useState("");
  const [raw, setRaw] = useState(false);
  const groups = shotAssetFields(kind).map(({ key, label }) => {
    const type = key === "scenes" ? "scene" : key === "props" ? "prop" : key === "products_in_shot" ? "product" : "character";
    const options = type === "character" ? characterReferenceForms(project?.characters).map((form) => ({
      name: form.name, id: form.ownerName, path: form.asset.character_sheet,
    })) : type === "scene" ? Object.entries(project?.scenes ?? {}).map(([name, row]) => ({ name, id: name, path: row.scene_sheet }))
      : type === "prop" ? Object.entries(project?.props ?? {}).map(([name, row]) => ({ name, id: name, path: row.prop_sheet }))
      : Object.entries(project?.products ?? {}).map(([name, row]) => ({ name, id: name, path: row.product_sheet }));
    return { key, label, type, options, names: (value[key] as string[] | undefined) ?? [] } as const;
  });
  return <section className="space-y-1.5 border-t border-border/50 pt-1">
    <div className="flex items-center justify-between">
      <span className="text-xs font-medium text-muted-foreground">{t("shots_assets")}</span>
      <Button size="xs" variant="ghost" className="h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground aria-pressed:bg-primary/10 aria-pressed:text-primary" aria-pressed={raw} onClick={() => setRaw(!raw)}>{t("shots_raw")}</Button>
    </div>
    <div className="flex flex-wrap gap-1.5">
      {groups.map(({ key, names, type, options }) => names.map((name) => {
        const asset = options.find((option) => normalizeAssetName(name) === normalizeAssetName(option.name));
        return <button key={key + name} type="button" className="flex max-w-full items-center gap-1 rounded-full bg-background/85 py-1 pr-2 pl-1 text-xs hover:bg-accent"
          onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: asset?.id ?? name }, "assets")}>
          {asset?.path ? <img alt="" className="size-6 rounded-full object-cover" src={API.getFileUrl(location.project, asset.path, fingerprint(asset.path), { width: 160 })} /> :
            <span className="rounded-full bg-warn/10 px-1.5 py-1 text-warn">{t("shots_missing_sheet")}</span>}
          <span className="truncate">{name}</span>
        </button>;
      }))}
      <Popover>
        <PopoverTrigger render={<Button size="icon-sm" className="rounded-full" variant="outline" disabled={disabled} aria-label={t("shots_add_asset")} />}><Plus /></PopoverTrigger>
        <PopoverContent align="start" className="glass-surface overflow-hidden rounded-xl">
          <Input value={query} onChange={(e) => setQuery(e.target.value)} aria-label={t("shots_find_asset")} placeholder={t("shots_find_asset")} />
          <div className="max-h-64 overflow-y-auto">
            {groups.map(({ key, label, names, options }) => <div key={key}>
              <p className="p-1.5 text-xs text-muted-foreground">{t(label)}</p>
              {options.filter(({ name }) => name.toLowerCase().includes(query.toLowerCase())).map(({ name, path }) => {
                const selected = names.some((n) => normalizeAssetName(n) === normalizeAssetName(name));
                return <Button key={name} variant="ghost" aria-pressed={selected} className="w-full justify-start" disabled={disabled}
                  onClick={() => patch({ [key]: selected ? names.filter((n) => normalizeAssetName(n) !== normalizeAssetName(name)) : [...names, name] })}>
                  {path && <img alt="" className="size-6 rounded-md object-cover" src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} />}
                  <span className="truncate">{name}</span>{selected && <Check className="ml-auto" />}
                </Button>;
              })}
            </div>)}
          </div>
        </PopoverContent>
      </Popover>
    </div>
    {raw && groups.map(({ key, label, names }) => <label key={key} className="grid gap-1 text-xs">
      {t(label)}<NamesInput names={names} placeholder={t("script_names")} onChange={(next) => patch({ [key]: next })} />
    </label>)}
  </section>;
}
