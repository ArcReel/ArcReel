import { useTranslation } from "react-i18next";
import { humanizePromptText } from "@/utils/reference-mentions";
import { identity, shotAssetFields, textFor, type Kind, type Shot } from "./content";

export function ShotSummary({ kind, shot }: { kind: Kind; shot?: Shot }) {
  const { t } = useTranslation("dashboard");
  if (!shot) return <span className="text-muted-foreground">—</span>;
  return (
    <div className="min-w-0 space-y-2 whitespace-pre-wrap wrap-anywhere text-sm">
      <strong>
        {identity(shot, kind)} · {shot.duration_seconds ?? "—"} s
      </strong>
      <p>{textFor(shot, kind)}</p>
      {shotAssetFields(kind).map(({ key, label }) =>
        Array.isArray(shot[key]) && shot[key].length > 0 ? (
          <p key={key}>
            {t(label)} · {shot[key].join(", ")}
          </p>
        ) : null,
      )}
      {(["source_text", "image_prompt", "video_prompt", "voiceover", "section", "note"] as const).map((key) =>
        shot[key] ? (
          <p className="text-muted-foreground" key={key}>
            {t(`script_${key}`)} ·{" "}
            {key === "video_prompt"
              ? humanizePromptText(String(shot[key]), { formatMentions: false })
              : String(shot[key])}
          </p>
        ) : null,
      )}
    </div>
  );
}
