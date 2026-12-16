import { useEffect, useReducer, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiRequestError } from "@/api/errors";
import { directorApi, type DirectorShot, type DirectorState } from "@/api/director";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { isResourceBusy } from "@/stores/tasks-store";
import type { DirectorScene } from "@/types/director";
import { errMsg } from "@/utils/async";
import { refreshAfterWrite } from "../shared/refreshAfterWrite";
import { actorMapping, cloneScene } from "./scene-model";
import { createHistory, editHistory } from "./director-store";
import { initialScene } from "./layout-presets";
import { isCurrent, type Candidate } from "./capture";
import type { ViewControls } from "./DirectorViewport";

function version(state: DirectorState) {
  return { binding_token: state.binding_token, expected_revision: state.revision };
}

export function useDirectorDraft(shot: DirectorShot, initial: DirectorState) {
  const { t } = useTranslation("dashboard");
  const [state, setState] = useState(initial);
  const [history, dispatch] = useReducer(editHistory, initial, (data) => createHistory(
    data.scene ? { ...data.scene, aspect_ratio: data.aspect_ratio } : initialScene(data.aspect_ratio, data.assets),
  ));
  const { scene } = history;
  const [baseline, setBaseline] = useState(initial.scene ?? scene);
  const dirty = JSON.stringify(baseline) !== JSON.stringify(scene);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const controls = useRef<ViewControls>(null);
  const running = useRef(false);
  const mounted = useRef(false);
  const urls = useRef(new Set<string>());
  useEffect(() => {
    mounted.current = true;
    const allocated = urls.current;
    return () => {
      mounted.current = false;
      allocated.forEach((url) => URL.revokeObjectURL(url));
      allocated.clear();
    };
  }, []);

  const edit = (next: DirectorScene) => dispatch({ type: "edit", scene: next });
  const run = async (action: () => Promise<void>) => {
    if (running.current) return false;
    running.current = true;
    setPending(true);
    setError("");
    try {
      await action();
      return true;
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 409) setError(t("director_conflict"));
      else setError(errMsg(err));
      return false;
    } finally {
      running.current = false;
      setPending(false);
    }
  };

  const acceptState = (updated: DirectorState) => {
    setState(updated);
    if (updated.script_fingerprint !== state.script_fingerprint) {
      setCandidates((items) => items.map((item) => ({ ...item, preview: null })));
    }
  };
  const persist = async (next: DirectorScene) => {
    if (state.scene_digest && JSON.stringify(next) === JSON.stringify(baseline)) return state;
    const result = await directorApi.saveDraft(shot, { ...version(state), scene: next });
    acceptState(result);
    // The server normalizes optional fields and quaternion signs. Keep a local
    // baseline for undo/redo equality and use only the server digest on writes.
    setBaseline(next);
    return result;
  };
  const save = () => run(async () => { await persist(scene); });
  useLeaveGuard({
    dirty: dirty || candidates.length > 0,
    saving: pending,
    title: candidates.length ? t("director_leave") : t("director_title"),
    save: dirty ? save : () => Promise.resolve(true),
  });

  const remove = (item: Candidate) => {
    URL.revokeObjectURL(item.url);
    urls.current.delete(item.url);
    setCandidates((current) => current.filter((c) => c.url !== item.url));
  };
  const preview = async (item: Candidate, saved: DirectorState) => {
    if (!saved.scene_digest || saved.scene_digest !== item.digest) throw new Error(t("director_stale"));
    const result = await directorApi.preview(shot, { ...version(saved), camera_id: item.scene.active_camera_id });
    setCandidates((current) => current.map((c) => c.url === item.url
      ? { ...c, preview: result, mapping: result.mapping ?? c.mapping, fingerprint: saved.script_fingerprint } : c));
  };
  const capture = () => run(async () => {
    const view = controls.current;
    if (!view) throw new Error(t("director_no_webgl"));
    const image = await view.capture(scene);
    if (!image) throw new Error(t("director_stale"));
    if (!mounted.current) return;
    const saved = await persist(scene);
    if (!mounted.current || !saved.scene_digest) return;
    const url = URL.createObjectURL(image);
    urls.current.add(url);
    const item: Candidate = {
      scene, digest: saved.scene_digest, fingerprint: saved.script_fingerprint, mapping: actorMapping(scene),
      image, url, preview: null,
    };
    setCandidates((current) => [item, ...current]);
    await preview(item, saved);
  });
  const restore = (item: Candidate) => run(async () => {
    edit(item.scene);
    await preview(item, await persist(item.scene));
  });
  const apply = (item: Candidate) => run(async () => {
    if (!item.preview || !isCurrent(item, scene, state.scene_digest) || dirty ||
        state.script_fingerprint !== item.fingerprint) throw new Error(t("director_stale"));
    if (isResourceBusy("storyboard", shot.projectName, shot.resourceId)) throw new Error(t("director_busy"));
    const result = await directorApi.apply(shot, {
      ...version(state), camera_id: item.scene.active_camera_id,
      expected_script_fingerprint: item.fingerprint, scene_digest: item.digest,
    }, item.image);
    if (await refreshAfterWrite(shot.projectName, t, { scope: { episodes: [shot.episode] } }) !== "success") {
      throw new Error(t("common:write_refresh_failed"));
    }
    acceptState(result);
    remove(item);
  });
  const copyPrevious = (resourceId: string) => run(async () => {
    const previous = await directorApi.getScene({ ...shot, resourceId });
    if (!previous.scene) throw new Error(t("director_no_previous"));
    edit(cloneScene(previous.scene, state.aspect_ratio, state.assets));
  });
  const restoreApplied = (snapshot: DirectorScene) => run(async () => {
    const applied = state.applied;
    if (!applied || !snapshot.cameras.some((camera) => camera.id === applied.camera_id)) {
      throw new Error(t("director_stale"));
    }
    // The immutable snapshot predates later asset renames. Match by object ID,
    // never by array position or by a former character name that may be reused.
    const next = structuredClone(snapshot);
    next.aspect_ratio = state.aspect_ratio;
    next.active_camera_id = applied.camera_id;
    const names = new Map(applied.mapping.map((entry) => [entry.object_id, entry.name]));
    for (const actor of next.objects) {
      const name = names.get(actor.id);
      if (actor.kind === "actor" && name) actor.asset = { type: "character", name };
    }
    edit(next);
    await persist(next);
  });
  const removed = (result: DirectorState) => {
    // Removal must not adopt a concurrent editor's draft revision.
    acceptState({ ...state, applied: null, script_fingerprint: result.script_fingerprint });
  };
  return {
    state, history, controls, dispatch, dirty, pending, error, edit, save, capture, candidates,
    apply, remove, restore, copyPrevious, restoreApplied, removed,
  };
}
