import { useTranslation } from "react-i18next";
import { create } from "zustand";

import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { isDemoProject } from "@/onboarding/demo-project";
import type { EditClip, EditTimelineReadout } from "@/types/edit-timeline";
import { errMsg } from "@/utils/async";
import { refreshAfterWrite } from "../shared/refreshAfterWrite";

interface Draft {
  clip: string;
  base: number;
  volume: number;
  saving?: boolean;
  error?: string;
}

// 切换时间线或后台刷新时保留原始基线。只有作者核对过新版本才能重新提交。
const useDrafts = create<Record<string, Draft | undefined>>(() => ({}));

export function ClipVolume({ project, readout, selected }: {
  project: string;
  readout: EditTimelineReadout;
  selected?: EditClip;
}) {
  const { t } = useTranslation("dashboard");
  const id = readout.timeline.id;
  const key = JSON.stringify([project, id]);
  const draft = useDrafts((state) => state[key]);
  const put = (value?: Draft) => useDrafts.setState({ [key]: value });
  const clip = draft ? readout.clips.find((item) => item.id === draft.clip) : selected;
  const stale = draft && draft.base !== readout.revision;
  const save = async () => {
    if (!draft || stale || !clip || useDrafts.getState()[key]?.saving) return false;
    put({ ...draft, saving: true, error: undefined });
    try {
      await API.editTimeline(project, id, {
        base_revision: draft.base,
        summary: t("edit_volume_summary", { clip: draft.clip, volume: Math.round(draft.volume * 100) }),
        operations: [{ op: "set_volume", clip: draft.clip, volume: draft.volume }],
      });
    } catch (error) {
      put({ ...draft, error: errMsg(error) });
      if (error instanceof ApiRequestError && error.status === 409) await refreshAfterWrite(project, t);
      return false;
    }
    put();
    return (await refreshAfterWrite(project, t)) === "success";
  };
  useLeaveGuard({ dirty: !!draft, saving: draft?.saving, save, discard: () => put() });
  if (isDemoProject(project) || (!draft && !selected)) return null;

  const volume = Math.round((draft?.volume ?? clip?.source_volume ?? 0) * 100);
  return (
    <div className="mt-3 grid gap-2 text-sm">
      <label className="grid gap-1">
        <span>{t("edit_volume_label", { clip: draft?.clip ?? clip?.id })} · {volume}%</span>
        <input
          className="w-full accent-primary"
          type="range" min={0} max={100} value={volume}
          disabled={!clip || !!stale || draft?.saving}
          onChange={(event) => {
            if (!clip) return;
            const next = event.currentTarget.valueAsNumber / 100;
            put(next === clip.source_volume ? undefined : { clip: clip.id, base: readout.revision, volume: next });
          }}
        />
      </label>
      {draft && (
        <>
          {stale ? (
            <p role="alert" className="text-warn">
              {clip ? t("edit_volume_conflict", { revision: readout.revision, volume: Math.round(clip.source_volume * 100) })
                : t("edit_volume_removed")}
            </p>
          ) : draft.error && <p role="alert" className="text-warn">{draft.error}</p>}
          <div className="flex flex-wrap gap-2">
            {stale ? clip && (
              <Button size="sm" onClick={() => put({ clip: clip.id, base: readout.revision, volume: draft.volume })}>
                {t("edit_volume_reviewed")}
              </Button>
            ) : (
              <Button size="sm" disabled={draft.saving} onClick={() => void save()}>{t("common:save")}</Button>
            )}
            <Button size="sm" variant="outline" disabled={draft.saving} onClick={() => put()}>
              {t("common:discard_changes")}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
