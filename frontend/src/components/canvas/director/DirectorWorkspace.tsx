import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Camera, Copy, Redo2, Save, Undo2 } from "lucide-react";
import type { TransformControlsMode } from "three/addons/controls/TransformControls.js";
import { directorApi, type DirectorShot, type DirectorState } from "@/api/director";
import { Button } from "@/components/ui/button";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { errMsg } from "@/utils/async";
import { downloadBlob } from "@/utils/download";
import { CompositionCard } from "./CompositionCard";
import { DirectorViewport } from "./DirectorViewport";
import { ObjectTree, type ShotAssets } from "./ObjectTree";
import { CameraPanel } from "./CameraPanel";
import { Inspector } from "./Inspector";
import { CaptureTray } from "./CaptureTray";
import { MotionTimeline } from "./MotionTimeline";
import { evaluate } from "./motion/evaluate";
import { PrevisPanel } from "./export/PrevisPanel";
import { PlanningPanel } from "./planning/PlanningPanel";
import { EnvironmentPanel } from "./EnvironmentPanel";
import { useDirectorDraft } from "./useDirectorDraft";
import { removeObject } from "./scene-model";

interface WorkspaceProps {
  shot: DirectorShot;
  previousId?: string;
  shotDurationMs?: number;
  references: ShotAssets;
  readOnly: boolean;
  busy: boolean;
}

export default function DirectorWorkspace(props: WorkspaceProps) {
  const { t } = useTranslation("dashboard");
  const [initial, setInitial] = useState<DirectorState | null>(null);
  const [error, setError] = useState("");
  const { projectName, episode, resourceId } = props.shot;
  useEffect(() => {
    const controller = new AbortController();
    void directorApi.getScene({ projectName, episode, resourceId }, controller.signal).then(
      (result) => { if (!controller.signal.aborted) setInitial(result); },
      (err) => { if (!controller.signal.aborted) setError(errMsg(err)); },
    );
    return () => controller.abort();
  }, [projectName, episode, resourceId]);
  if (error) return <p role="alert" className="p-4 text-destructive">{error}</p>;
  if (!initial) return <p role="status" className="p-4">{t("common:loading")}</p>;
  const unavailable = typeof WebGL2RenderingContext === "undefined";
  if (unavailable || initial.enabled === false || props.readOnly) {
    return (
      <div className="space-y-3 p-4">
        <p role="status">{t(unavailable ? "director_no_webgl" : "director_disabled")}</p>
        {initial.applied && <CompositionCard shot={props.shot} applied={initial.applied}
          canRemove={!props.readOnly} disabled={props.busy} onRemoved={setInitial} />}
      </div>
    );
  }
  return <Editor {...props} initial={initial} />;
}

function Editor({ initial, shot, previousId, shotDurationMs, references, busy }: WorkspaceProps & { initial: DirectorState }) {
  const { t } = useTranslation("dashboard");
  const draft = useDirectorDraft(shot, initial);
  const { history, edit, controls, state, dispatch, dirty, pending } = draft;
  const { scene } = history;
  const [selected, select] = useState<string | null>(scene.objects[0]?.id ?? null);
  const [mode, setMode] = useState<TransformControlsMode>("translate");
  const [snap, setSnap] = useState(false);
  const [webglReady, setReady] = useState(false);
  const [environmentReady, setEnvironmentReady] = useState(false);
  const ready = webglReady && environmentReady;
  const [removing, setRemoving] = useState(false);
  const [preview, setPreview] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [timeMs, seek] = useState(0);
  // Only the viewport sees the evaluated frame. Draft writes and undo always use the base scene.
  const displayScene = preview ? evaluate(scene, timeMs) : scene;
  const locked = pending || removing || exporting;
  function currentView() {
    if (!controls.current) throw new Error(t("director_no_webgl"));
    return controls.current;
  }
  const object = scene.objects.find((o) => o.id === selected);
  const unbound = scene.objects.some((o) => o.kind === "actor" && !o.hidden && !o.asset);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = root.current;
    const keydown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || locked || event.altKey) return;
      const target = event.target;
      if (!(target instanceof HTMLElement) || target.closest("input, textarea, select, [contenteditable=true]")) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        event.preventDefault();
        dispatch({ type: event.shiftKey ? "redo" : "undo" });
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        void draft.save();
      } else if (!preview && event.key === "Delete" && selected) {
        event.preventDefault();
        edit(removeObject(scene, selected));
      }
    };
    element?.addEventListener("keydown", keydown);
    return () => element?.removeEventListener("keydown", keydown);
  }, [draft, dispatch, edit, locked, preview, scene, selected]);

  return (
    <div ref={root} className="relative flex min-h-0 flex-1 flex-col overflow-y-auto text-xs">
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <Button variant="ghost" size="icon-sm" aria-label={t("common:undo")} disabled={locked || !history.past.length}
          onClick={() => dispatch({ type: "undo" })}><Undo2 /></Button>
        <Button variant="ghost" size="icon-sm" aria-label={t("director_redo")} disabled={locked || !history.future.length}
          onClick={() => dispatch({ type: "redo" })}><Redo2 /></Button>
        {!preview && previousId && <Button size="sm" variant="outline" disabled={locked} onClick={() => void draft.copyPrevious(previousId)}>
          <Copy />{t("director_previous")}
        </Button>}
        <span className="flex-1 text-muted-foreground" role="status">
          {pending ? t("common:loading") : dirty ? t("common:unsaved_changes") : state.revision > 0 ? t("common:save_status_saved") : null}
        </span>
        <Button variant="outline" size="sm" disabled={locked || (!dirty && state.revision > 0)} onClick={() => void draft.save()}>
          <Save />{t("director_save")}
        </Button>
        <Button size="sm" disabled={locked || !ready || preview} onClick={() => void draft.capture()}>
          <Camera />{t("director_capture")}
        </Button>
      </div>
      {draft.error && <div role="alert" className="flex flex-wrap items-center gap-2 px-4 py-2 text-destructive">
        {draft.error}
        <Button variant="outline" size="xs" onClick={() => downloadBlob(
          new Blob([JSON.stringify(scene)], { type: "application/json" }), "director.json",
        )}>{t("director_export")}</Button>
      </div>}
      {state.invalid_assets.length > 0 &&
        <p className="px-4 py-2 text-warn">{t("director_invalid", { names: state.invalid_assets.join(", ") })}</p>}
      {unbound && <p className="px-4 py-2 text-warn">{t("director_rebind")}</p>}
      <div inert={locked} className="grid flex-1 grid-cols-1 @4xl:min-h-0 @4xl:grid-cols-[13rem_minmax(0,1fr)_17rem]">
        <aside inert={preview} className="relative min-w-0 border-r p-3 @4xl:overflow-y-auto">
          <ObjectTree scene={scene} selected={selected} select={select} edit={edit} assets={state.assets} references={references} />
          {!preview && <PlanningPanel shot={shot} scene={scene} edit={edit} state={state} previousId={previousId} />}
          {!preview && <EnvironmentPanel shot={shot} scene={scene} edit={edit} />}
        </aside>
        <div className="order-first flex min-h-0 min-w-0 flex-col @4xl:order-none">
          <div className="flex flex-wrap items-center gap-1 border-b p-2">
            <Button size="xs" variant={preview ? "default" : "outline"} aria-pressed={preview}
              onClick={() => setPreview(!preview)}>{t(preview ? "director_static" : "director_motion")}</Button>
            {!preview && (["translate", "rotate", "scale"] as const).map((action) =>
              <Button key={action} size="xs" variant={action === mode ? "secondary" : "ghost"} aria-pressed={action === mode}
                onClick={() => setMode(action)}>{t(`director_${action}`)}</Button>)}
            {!preview && <Button size="xs" variant={snap ? "secondary" : "ghost"} aria-pressed={snap}
              onClick={() => setSnap(!snap)}>{t("director_snap")}</Button>}
            <span className="flex-1" />
            {(["top", "front", "reset"] as const).map((preset) =>
              <Button key={preset} size="xs" variant="outline" disabled={!ready}
                onClick={() => controls.current?.view(preset)}>{t(`director_${preset}`)}</Button>)}
          </div>
          <LazyBoundary variant="pane">
            <DirectorViewport shot={shot} onEnvironmentReady={setEnvironmentReady}
              scene={displayScene} selected={preview ? null : selected} mode={mode} snap={snap}
              edit={edit} select={select} controls={controls} onReady={setReady} />
          </LazyBoundary>
        </div>
        <aside className="relative min-w-0 space-y-4 border-l p-3 @4xl:overflow-y-auto">
          {preview && <MotionTimeline scene={scene} edit={edit} timeMs={timeMs} seek={seek} shotDurationMs={shotDurationMs} />}
          {!preview && state.applied && <CompositionCard shot={shot} applied={state.applied}
            key={`${state.applied.scene_digest}:${state.applied.image_digest}`} canRemove disabled={busy || locked}
            changed={dirty || state.scene_digest !== state.applied.scene_digest}
            onRestore={(snapshot) => void draft.restoreApplied(snapshot)} onRemoved={draft.removed} onSubmitting={setRemoving} />}
          {!preview && <CameraPanel scene={scene} edit={edit} controls={controls} ready={ready} />}
          {!preview && object && <Inspector key={object.id} scene={scene} object={object} edit={edit} select={select} assets={state.assets} />}
        </aside>
      </div>
      {preview && <div className="border-t px-4 py-2">
        <PrevisPanel shot={shot} scene={scene} disabled={!ready || pending || removing}
          renderFrame={(sample) => currentView().renderFrame(sample)}
          exportGlb={() => currentView().exportGlb(scene)} onBusyChange={setExporting} />
      </div>}
      <div inert={locked} hidden={preview}>
        <CaptureTray scene={scene} candidates={draft.candidates} digest={state.scene_digest} disabled={busy || locked}
          apply={(item) => void draft.apply(item)} restore={(item) => void draft.restore(item)} remove={draft.remove} />
      </div>
    </div>
  );
}
