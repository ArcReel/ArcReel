import { useState, type PointerEvent } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { DirectorCamera, DirectorObject, DirectorScene, DirectorVec3 } from "@/types/director";
import { moves, paths, pathTrack, preset, type Preset } from "./paths";
import type { Track } from "./tracks";

type Point = [number, number];

function point(event: PointerEvent<SVGSVGElement>): Point {
  const rect = event.currentTarget.getBoundingClientRect();
  const bound = (u: number) => Math.max(0, Math.min(1, u));
  return [bound((event.clientX - rect.left) / rect.width) * 200, bound((event.clientY - rect.top) / rect.height) * 100];
}

/** XZ top view, 20 drawing units per metre. The first point anchors the path to the base pose. */
function DrawingPad({ position, apply }: { position: DirectorVec3; apply: (points: DirectorVec3[]) => void }) {
  const { t } = useTranslation("dashboard");
  const [points, setPoints] = useState<Point[]>([]);
  const [x, y, z] = position;
  return (
    <>
      <svg viewBox="0 0 200 100" preserveAspectRatio="none" aria-label={t("director_draw_path")}
        className="aspect-[2/1] w-full touch-none cursor-crosshair rounded-md border bg-muted text-primary select-none"
        onPointerDown={(event) => {
          if (event.button !== 0 || !event.isPrimary) return;
          event.currentTarget.setPointerCapture(event.pointerId);
          setPoints([point(event)]);
        }}
        onPointerMove={(event) => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
          const next = point(event);
          setPoints((prev) => {
            const last = prev.at(-1);
            if (!last || Math.hypot(next[0] - last[0], next[1] - last[1]) < 2) return prev;
            return [...prev.slice(0, 255), next];
          });
        }}
        onPointerCancel={() => setPoints([])}
      >
        <path d="M100 0V100M0 50H200" stroke="currentColor" opacity=".2" />
        <polyline points={points.map((p) => p.join(",")).join(" ")} stroke="currentColor" fill="none" />
      </svg>
      <Button size="xs" variant="outline" disabled={points.length < 2}
        onClick={() => apply(points.map(([u, v]) => [x + (u - points[0][0]) / 20, y, z + (v - points[0][1]) / 20]))}>
        {t("director_replace_path")}
      </Button>
    </>
  );
}

export function PathEditor({ scene, target, duration, apply }: {
  scene: DirectorScene; target: DirectorCamera | DirectorObject; duration: number;
  apply: (track: Track<"position" | "look_at">) => void;
}) {
  const { t } = useTranslation("dashboard");
  const [kind, setKind] = useState<Preset | "draw">("line");
  const presets = "look_at" in target ? [...paths, ...moves] : paths;
  return (
    <div className="grid min-w-0 gap-1">
      <select className="h-8 min-w-0 rounded-md border bg-background px-2" aria-label={t("director_path")}
        value={kind} onChange={(e) => setKind(e.target.value as Preset | "draw")}>
        {presets.map((p) => <option key={p} value={p}>{t(`director_path_${p}`)}</option>)}
        <option value="draw">{t("director_draw_path")}</option>
      </select>
      {kind === "draw" ? (
        <DrawingPad position={target.position} apply={(points) => apply(pathTrack(target.id, points, duration))} />
      ) : (
        <Button size="xs" variant="outline" onClick={() => apply(preset(scene, target, kind, duration))}>
          {kind === "pan" ? t("director_replace_aim") : t("director_replace_path")}
        </Button>
      )}
    </div>
  );
}
