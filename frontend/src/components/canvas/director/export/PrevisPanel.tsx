import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { DirectorShot } from "@/api/director";
import { ApiRequestError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import type { DirectorScene } from "@/types/director";
import { downloadBlob } from "@/utils/download";
import { FPS } from "../motion/tracks";
import { encodePrevis } from "./encoder";
import { cameraExchange, durationMs, frameCount, MAX_DURATION_MS, type RenderFrame } from "./frame-renderer";
import { messages } from "./messages";

interface Props {
  scene: DirectorScene;
  shot: DirectorShot;
  renderFrame: RenderFrame;
  exportGlb: () => Promise<Blob>;
  disabled?: boolean;
  onBusyChange?: (busy: boolean) => void;
}

export function PrevisPanel(props: Props) {
  const { projectName, episode, resourceId } = props.shot;
  return <ShotExport key={JSON.stringify([projectName, episode, resourceId])} {...props} />;
}

type Format = "mp4" | "glb" | "json";

function ShotExport({ scene, shot, renderFrame, exportGlb, disabled, onBusyChange }: Props) {
  const { i18n } = useTranslation();
  const text = messages(i18n.resolvedLanguage ?? i18n.language);
  const active = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState<Format | null>(null);
  const [progress, setProgress] = useState(0);
  const [notice, setNotice] = useState<"failed" | "cancelled" | "quota" | "busy" | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const ms = durationMs(scene);
  const count = ms > MAX_DURATION_MS || !Number.isInteger(ms) || ms <= 0 ? 0 : frameCount(ms);
  const blocked = !!disabled || !!busy || !count;
  const filename = `previs-E${shot.episode}-${shot.resourceId}`;

  useEffect(() => () => { active.current?.abort(); }, []);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);

  async function start(format: Format) {
    if (blocked || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const { signal } = controller;
    setBusy(format);
    setProgress(0);
    setNotice(null);
    onBusyChange?.(true);
    try {
      const blob = format === "mp4" ? await encodePrevis(shot, scene, renderFrame, signal, setProgress)
        : format === "glb" ? await exportGlb()
          : new Blob([JSON.stringify(cameraExchange(scene), null, 2)], { type: "application/json" });
      signal.throwIfAborted();
      if (format === "mp4") setPreview(URL.createObjectURL(blob));
      downloadBlob(blob, `${filename}.${format}`);
    } catch (error) {
      setNotice(signal.aborted ? "cancelled" : error instanceof RangeError ? "quota"
        : error instanceof ApiRequestError && error.status === 429 ? "busy" : "failed");
    } finally {
      active.current = null;
      setBusy(null);
      onBusyChange?.(false);
    }
  }

  return (
    <section aria-label={text.title} className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
      <Button size="xs" variant="outline" disabled={blocked} onClick={() => void start("mp4")}>{text.video}</Button>
      <Button size="xs" variant="outline" disabled={blocked} onClick={() => void start("glb")}>{text.glb}</Button>
      <Button size="xs" variant="outline" disabled={blocked} title={text.lens}
        onClick={() => void start("json")}>{text.camera}</Button>
      {!count ? <span role="status">{text.limit}</span> : (
        <span className="text-muted-foreground tabular-nums">{ms / 1000} s · {FPS} FPS</span>
      )}
      {busy && <>
        <progress aria-label={text.title} className="w-20" max={count}
          value={busy === "mp4" && progress < count ? progress : undefined} />
        <span className="tabular-nums">{busy === "mp4" && progress < count ? `${progress}/${count}` : text.encoding}</span>
        <Button size="xs" variant="ghost" onClick={() => active.current?.abort()}>{text.cancel}</Button>
      </>}
      {notice && <span role={notice === "cancelled" ? "status" : "alert"}>{text[notice]}</span>}
      {preview && (
        <details className="min-w-0">
          <summary className="cursor-pointer">{text.latest}</summary>
          <video className="my-1 max-h-52 w-full" muted playsInline controls src={preview} aria-label={text.latest} />
          <a className="underline" href={preview} download={`${filename}.mp4`}>{text.download}</a>
        </details>
      )}
    </section>
  );
}
