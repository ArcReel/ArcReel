import { useTranslation } from "react-i18next";
import { AUDIO_ROLES, type AudioRole } from "@/types/edit-timeline";
import { useTimelineMaterials } from "./useTimelineMaterials";
import { useEditSession } from "./edit-session";

const control = "focus-ring w-full min-w-0 rounded-md border bg-background px-2 py-1.5 text-xs";

export function AudioRoleSelect({ value, disabled, onChange }: {
  value: AudioRole; disabled?: boolean; onChange: (value: AudioRole) => void;
}) {
  const { t } = useTranslation("dashboard");
  return <label className="grid gap-1 text-xs">{t("edit_audio_role")}
    <select className={control} disabled={disabled} value={value} onChange={event => onChange(event.target.value as AudioRole)}>
      {AUDIO_ROLES.map(role => <option key={role} value={role}>{t(`edit_role_${role}`)}</option>)}
    </select>
  </label>;
}

export function RebindMaterial({ clip, audio, disabled }: { clip: string; audio: boolean; disabled: boolean }) {
  const session = useEditSession();
  const { t } = useTranslation("dashboard");
  const { items, error } = useTimelineMaterials(session.project, true, session.view?.readout.revision);
  return <label className="grid gap-1 text-xs text-warn">{error || t("edit_clip_status_missing")}
    <select className={control} value="" disabled={disabled} onChange={event => {
      void session.commit(t("edit_rebind"), [{ op: "rebind_material", clip, material_id: event.target.value }]);
    }}>
      <option value="" disabled>{t("edit_rebind")}</option>
      {items?.filter(item => (item.media_type === "audio") === audio).map(item =>
        <option key={item.id} value={item.id}>{item.name}</option>)}
    </select>
  </label>;
}
