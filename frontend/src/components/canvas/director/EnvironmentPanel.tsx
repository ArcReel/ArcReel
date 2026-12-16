import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { DirectorShot } from "@/api/director";
import { ApiRequestError } from "@/api/errors";
import { apiTransport } from "@/api/transport";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { DirectorScene } from "@/types/director";
import type { DirectorCrowd, DirectorEnvironment } from "@/types/director-environment";
import { errMsg } from "@/utils/async";
import { importsEndpoint } from "./environment/loader";

export { DirectorEnvironmentView } from "./environment/EnvironmentView";

interface Props {
  shot: DirectorShot;
  scene: DirectorScene;
  edit: (scene: DirectorScene) => void;
}

interface Catalog {
  binding_token: string;
  files: string[];
  scenes: string[];
}

const selectClass = "h-8 min-w-0 rounded-md border bg-background px-2";
const defaultCrowd: DirectorCrowd = { rows: 3, columns: 6, spacing: 1.2, x: 0, z: -3 };

function Numeric({ label, value, min, max, step = 0.1, change }: {
  label: string; value: number; min: number; max: number; step?: number; change: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <label className="grid min-w-0 gap-1 text-muted-foreground">
      {label}
      <Input
        type="number" mono className="text-foreground" value={draft ?? value} min={min} max={max} step={step}
        onChange={(event) => setDraft(event.currentTarget.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") { event.stopPropagation(); setDraft(null); }
        }}
        onBlur={() => {
          const number = Number(draft);
          if (draft && Number.isFinite(number)) {
            const next = Math.min(max, Math.max(min, step === 1 ? Math.round(number) : number));
            if (next !== value) change(next);
          }
          setDraft(null);
        }}
      />
    </label>
  );
}

function Panel({ endpoint, scene, edit }: Props & { endpoint: string }) {
  const { t } = useTranslation("directorEnvironment");
  const [catalog, setCatalog] = useState<Catalog>();
  const [source, setSource] = useState("");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const latest = useRef<((patch: DirectorEnvironment) => void) | null>(null);
  useLayoutEffect(() => {
    latest.current = (patch) => edit({ ...scene, environment: { ...scene.environment, ...patch } });
    return () => { latest.current = null; };
  }, [scene, edit]);
  useEffect(() => {
    const controller = new AbortController();
    void apiTransport.request<Catalog>(endpoint, { signal: controller.signal }).then(
      (result) => { if (!controller.signal.aborted) setCatalog(result); },
      (err) => { if (!controller.signal.aborted) setError(errMsg(err)); },
    );
    return () => controller.abort();
  }, [endpoint]);

  const env = scene.environment ?? {};
  const { crowd } = env;
  const change = (patch: DirectorEnvironment) => edit({ ...scene, environment: { ...env, ...patch } });
  const upload = async (input: File | string) => {
    if (!catalog || uploading || !input) return;
    if (typeof input !== "string" && input.size > 32 * 1024 * 1024) {
      setError(t("limits"));
      return;
    }
    const body = new FormData();
    body.set("binding_token", catalog.binding_token);
    if (typeof input === "string") body.set("scene", input);
    else body.set("file", input);
    setUploading(true);
    setError("");
    try {
      const { file } = await apiTransport.request<{ file: string }>(endpoint, { method: "POST", headers: {}, body });
      if (!latest.current) return;
      setCatalog({ ...catalog, files: [...new Set([...catalog.files, file])].sort() });
      latest.current(file.endsWith(".glb") ? { model: file } : { panorama: file });
    } catch (err) {
      setError(err instanceof ApiRequestError && (err.status === 413 || err.status === 422) ? t("limits") : errMsg(err));
    } finally {
      setUploading(false);
    }
  };
  return (
    <section className="grid min-w-0 gap-2 border-t pt-3 text-xs">
      <h3 className="font-medium">{t("title")}</h3>
      <fieldset className="grid min-w-0 gap-2" disabled={uploading || !catalog}>
        <legend className="sr-only">{t("import")}</legend>
        <label className="grid min-w-0 gap-1">
          {t("import")}
          <Input type="file" accept=".glb,.png,.jpg,.jpeg" onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            if (file) void upload(file);
            event.currentTarget.value = "";
          }} />
        </label>
        <p className="text-muted-foreground">{t("formats")}</p>
        {!!catalog?.scenes.length && (
          <>
            <label className="grid min-w-0 gap-1">
              {t("fromScene")}
              <select value={source} className={selectClass} onChange={(event) => setSource(event.target.value)}>
                <option value="">{t("none")}</option>
                {catalog.scenes.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
            <Button type="button" size="xs" variant="outline" disabled={!source}
              onClick={() => void upload(source)}>{t("importPanorama")}</Button>
          </>
        )}
      </fieldset>
      {uploading && <p role="status">{t("uploading")}</p>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {(["model", "panorama"] as const).map((kind) => {
        const files = new Set((catalog?.files ?? []).filter((file) => file.endsWith(".glb") === (kind === "model")));
        const current = env[kind];
        if (current) files.add(current);
        return (
          <label key={kind} className="grid min-w-0 gap-1">
            {t(kind)}
            <select className={selectClass} value={current ?? ""} disabled={uploading}
              onChange={(event) => change({ [kind]: event.target.value || null })}>
              <option value="">{t("none")}</option>
              {[...files].map((file) => (
                <option key={file} value={file}>{file.slice(0, 12)}…{file.slice(-4)}</option>
              ))}
            </select>
          </label>
        );
      })}
      {env.panorama && <p className="text-muted-foreground">{t("distant")}</p>}
      <div className="grid grid-cols-2 gap-2">
        {env.panorama && <>
          <Numeric label={t("rotation")} min={-180} max={180} step={1} value={env.rotation ?? 0}
            change={(rotation) => change({ rotation })} />
          <Numeric label={t("brightness")} min={0} max={4} value={env.brightness ?? 1}
            change={(brightness) => change({ brightness })} />
        </>}
        {env.model && <Numeric label={t("scale")} min={0.01} max={1000} step={0.01} value={env.scale ?? 1}
          change={(scale) => change({ scale })} />}
        <Numeric label={t("light")} min={0} max={4} value={env.light ?? 1} change={(light) => change({ light })} />
      </div>
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={!!crowd} onChange={(event) => change({
          crowd: event.target.checked ? { ...defaultCrowd } : null,
        })} />
        {t("crowd")}
      </label>
      {crowd && (
        <div className="grid grid-cols-2 gap-2">
          {(["rows", "columns", "spacing", "x", "z"] as const).map((key) => {
            const count = key === "rows" || key === "columns";
            const spacing = key === "spacing";
            return <Numeric key={key} label={t(key)} value={crowd[key]} min={count ? 1 : spacing ? 0.5 : -1000}
              max={count ? 20 : spacing ? 10 : 1000} step={count ? 1 : 0.1}
              change={(value) => change({ crowd: { ...crowd, [key]: value } })} />;
          })}
        </div>
      )}
    </section>
  );
}

export function EnvironmentPanel(props: Props) {
  const endpoint = importsEndpoint(props.shot);
  return <Panel key={endpoint} endpoint={endpoint} {...props} />;
}
