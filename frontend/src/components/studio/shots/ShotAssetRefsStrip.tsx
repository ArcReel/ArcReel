import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Check, Plus } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import { characterReferenceForms, sceneReferenceForms, normalizeAssetName } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { shotAssetFields, type Kind, type Shot } from "../script/content";
import { NamesInput } from "../script/ShotForm";

export function ShotAssetRefsStrip({ kind, value, patch, disabled, children }: {
  children?: ReactNode;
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
      name: form.name, id: form.name, path: form.asset.character_sheet,
    })) : type === "scene" ? sceneReferenceForms(project?.scenes).map((form) => ({
      name: form.name, id: form.name, path: form.asset.scene_sheet,
    }))
      : type === "prop" ? Object.entries(project?.props ?? {}).map(([name, row]) => ({ name, id: name, path: row.prop_sheet }))
      : Object.entries(project?.products ?? {}).map(([name, row]) => ({ name, id: name, path: row.product_sheet }));
    return { key, label, type, options, names: (value[key] as string[] | undefined) ?? [] } as const;
  });
  const totalLinked = groups.reduce((sum, g) => sum + g.names.length, 0);
  return <section className="space-y-2 border-t border-border/50 pt-2.5">
    <div className="flex items-center justify-between gap-2">
      <span className="text-xs font-medium text-muted-foreground">{t("shots_assets")}</span>
      <div className="flex items-center gap-1">
        <Popover>
          <PopoverTrigger render={
            <Button size="xs" variant="ghost" className="h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground" disabled={disabled} aria-label={t("shots_add_asset")} />
          }>
            <Plus className="size-3" />{t("common:add")}
          </PopoverTrigger>
          <PopoverContent align="end" className="glass-surface w-60 overflow-hidden rounded-xl p-1.5">
            <Input value={query} onChange={(e) => setQuery(e.target.value)} aria-label={t("shots_find_asset")} placeholder={t("shots_find_asset")} className="h-8 text-xs" />
            <div className="mt-1.5 max-h-60 overflow-y-auto">
              {groups.map(({ key, label, names, options }) => options.length > 0 && <div key={key} className="mb-1">
                <p className="px-2 py-1 text-[11px] font-medium text-muted-foreground">{t(label)}</p>
                {options.filter(({ name }) => name.toLowerCase().includes(query.toLowerCase())).map(({ name, path }) => {
                  const selected = names.some((n) => normalizeAssetName(n) === normalizeAssetName(name));
                  return <Button key={name} variant="ghost" size="sm" aria-pressed={selected} className="w-full justify-start text-xs" disabled={disabled}
                    onClick={() => patch({ [key]: selected ? names.filter((n) => normalizeAssetName(n) !== normalizeAssetName(name)) : [...names, name] })}>
                    {path && <img alt="" className="size-5 rounded-md object-cover" src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} />}
                    <span className="truncate">{name}</span>{selected && <Check className="ml-auto size-3.5 text-primary" />}
                  </Button>;
                })}
              </div>)}
            </div>
          </PopoverContent>
        </Popover>
        <Button size="xs" variant="ghost" className="h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground aria-pressed:bg-primary/10 aria-pressed:text-primary" aria-pressed={raw} onClick={() => setRaw(!raw)}>{t("shots_raw")}</Button>
      </div>
    </div>
    {(totalLinked > 0 || children) && (
      <div className="flex flex-wrap gap-1.5">
        {groups.map(({ key, names, type, options }) => names.map((name) => {
          const asset = options.find((option) => normalizeAssetName(name) === normalizeAssetName(option.name));
          return <button key={key + name} type="button"
            className="inline-flex h-7 max-w-full items-center gap-1.5 rounded-full border border-border/50 bg-background/85 pr-2.5 pl-1.5 text-xs transition-colors hover:border-border hover:bg-accent"
            onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: asset?.id ?? name })}>
            {asset?.path ? (
              <img alt="" className="size-5 rounded-full object-cover" src={API.getFileUrl(location.project, asset.path, fingerprint(asset.path), { width: 160 })} />
            ) : (
              <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warn" />
            )}
            <span className="truncate font-medium text-foreground">{name}</span>
            {!asset?.path && <span className="shrink-0 text-[11px] text-warn">{t("shots_missing_sheet")}</span>}
          </button>;
        }))}
        {children}
      </div>
    )}
    {raw && groups.map(({ key, label, names }) => <label key={key} className="grid gap-1 text-xs">
      {t(label)}<NamesInput names={names} placeholder={t("script_names")} onChange={(next) => patch({ [key]: next })} />
    </label>)}
  </section>;
}
