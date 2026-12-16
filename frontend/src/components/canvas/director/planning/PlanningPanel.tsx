import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { DirectorShot, DirectorState } from "@/api/director";
import { ApiRequestError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import type { DirectorScene } from "@/types/director";
import { errMsg } from "@/utils/async";
import { activeCamera } from "../camera-model";
import { cameraLabel, proxyLabel } from "../display-labels";
import { minimumCast, requestPlan, templates, type Action, type Proposal } from "./api";
import { planningMessages } from "./messages";

interface Props {
  shot: DirectorShot;
  scene: DirectorScene;
  edit: (scene: DirectorScene) => void;
  state: DirectorState;
  previousId?: string;
}

type Review = { action: Action; base: DirectorScene; proposal: Proposal };

export function PlanningPanel(props: Props) {
  const { projectName, episode, resourceId } = props.shot;
  return <ShotPlanner key={JSON.stringify([projectName, episode, resourceId])} {...props} />;
}

function ShotPlanner({ shot, scene, edit, state, previousId }: Props) {
  const { t, i18n } = useTranslation("common");
  const labels = planningMessages(i18n.resolvedLanguage ?? i18n.language);
  const [confirming, setConfirming] = useState(false);
  const [includePrevious, setIncludePrevious] = useState(false);
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function run(action: Action) {
    if (pending.current || (action === "text" && !confirming)) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setReview(null);
    setConfirming(false);
    setError("");
    try {
      const proposal = await requestPlan(
        shot, action, state, scene, Boolean(previousId && includePrevious), controller.signal,
      );
      if (!controller.signal.aborted) setReview({ action, base: scene, proposal });
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(action === "text" && err instanceof ApiRequestError && err.status === 502 ? labels.invalid : errMsg(err));
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  // The editor stores immutable scenes. Never dispatch from a response callback, even for free presets.
  const result = review?.proposal;
  const stale = result && (result.stale || review.base !== scene || result.revision !== state.revision ||
    result.binding_token !== state.binding_token || result.script_fingerprint !== state.script_fingerprint ||
    result.scene.aspect_ratio !== state.aspect_ratio);
  const checking = review?.action === "inspect";
  const wrap = "h-auto min-h-6 max-w-full whitespace-normal";
  return (
    <section className="grid min-w-0 gap-2 border-t pt-3 text-xs [overflow-wrap:anywhere]">
      <h3 className="text-sm font-medium">{labels.title}</h3>
      <p className="text-muted-foreground">{labels.free}</p>
      <div className="flex flex-wrap gap-1">
        {templates.map((template) =>
          <Button key={template} type="button" size="xs" variant="outline" className={wrap}
            disabled={busy || state.assets.length < minimumCast[template]}
            onClick={() => void run(template)}>{labels[template]}</Button>)}
        <Button type="button" size="xs" variant="secondary" className={wrap} disabled={busy}
          onClick={() => void run("inspect")}>{labels.inspect}</Button>
        <Button type="button" size="xs" variant="outline" className={wrap} disabled={busy}
          aria-expanded={confirming} onClick={() => {
            setConfirming(!confirming);
            setIncludePrevious(false);
          }}>{labels.text}</Button>
      </div>
      {confirming && (
        <div className="grid gap-2 rounded-md border p-2">
          <p>{labels.charge}</p>
          {previousId && <label className="flex items-start gap-2">
            <input type="checkbox" checked={includePrevious} onChange={(e) => setIncludePrevious(e.target.checked)} />
            {labels.previous}
          </label>}
          <Button type="button" size="xs" className={wrap}
            onClick={() => void run("text")}>{labels.confirm}</Button>
          <Button type="button" size="xs" variant="ghost" onClick={() => setConfirming(false)}>{t("cancel")}</Button>
        </div>
      )}
      {busy && <p role="status">{t("loading")}</p>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {result && (
        <div className="grid min-w-0 gap-2 rounded-md bg-muted/50 p-2" aria-live="polite">
          {!checking && <>
            <SceneSummary title={labels.current} scene={scene} labels={labels} />
            <SceneSummary title={labels.proposed} scene={result.scene} labels={labels} />
          </>}
          <p className="text-muted-foreground">{result.compared_previous ? labels.compared : labels.local}</p>
          {result.warnings.length === 0 ? <p>{labels.clear}</p> : (
            <ul className="grid gap-1 text-warn">
              {result.warnings.map(({ code, subjects }, i) =>
                <li key={`${code}-${i}`}>{labels[code]} · {subjects.join(" / ")}</li>)}
            </ul>
          )}
          {stale && <p className="text-warn">{labels.stale}</p>}
          <div className="flex flex-wrap gap-1">
            {!checking && <Button type="button" size="xs" className={wrap} disabled={stale} onClick={() => {
              if (stale) return;
              edit(result.scene);
              setReview(null);
            }}>{labels.accept}</Button>}
            <Button type="button" size="xs" variant="ghost" onClick={() => setReview(null)}>{t("close")}</Button>
          </div>
        </div>
      )}
    </section>
  );
}

function SceneSummary({ title, scene, labels }: {
  title: string; scene: DirectorScene; labels: ReturnType<typeof planningMessages>;
}) {
  const { t } = useTranslation("dashboard");
  const camera = activeCamera(scene);
  const coordinates = (values: number[]) => values.map((v) => Number(v.toFixed(2))).join(", ");
  return (
    <div className="grid gap-1 tabular-nums">
      <strong>{title}</strong>
      <span>{labels.objects}: {scene.objects.length} · {labels.tracks}: {scene.motion?.tracks.length ?? 0}</span>
      {scene.objects.map((o) => o.kind === "actor" && !o.hidden &&
        <span key={o.id}>{o.asset?.name ?? o.name ?? proxyLabel(t, o.proxy)} · ({coordinates(o.position)})</span>)}
      <span>{labels.camera}: {cameraLabel(t, camera)} · ({coordinates(camera.position)}) · {Number(camera.vertical_fov.toFixed(1))}°</span>
    </div>
  );
}
