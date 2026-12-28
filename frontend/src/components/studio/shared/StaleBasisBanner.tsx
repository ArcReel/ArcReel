import { memo, useId, useState } from "react";
import { ChevronDown, Clock } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import type { StaleBasisDiff } from "@/types";
import { AssetImageDialog } from "../assets/dialogs/AssetImageDialog";
import { diffWords } from "./word-diff";

interface StaleBasisBannerProps {
  project: string;
  name: string;
  diff?: Partial<StaleBasisDiff> | null;
  disabled: boolean;
  dirty: boolean;
  onKeep: (token: string) => Promise<boolean>;
}

export function StaleBasisBanner({ project, name, diff, disabled, dirty, onKeep }: StaleBasisBannerProps) {
  const { t } = useTranslation(["dashboard", "assets"]);
  const [expanded, setExpanded] = useState(false);
  const [writing, setWriting] = useState(false);
  const hintId = useId();
  const title = diff?.reasons?.map(reason => reason === "description_changed"
    ? t("assets:gallery_marker.description")
    : t(`dashboard:shots_${reason}`)).join(" · ") || t("shots_stale");
  const hint = dirty ? t("shots_keep_save_first") : undefined;
  const keepDisabled = disabled || dirty || writing;
  const keep = async () => {
    if (keepDisabled || !diff?.keep_token) return;
    setWriting(true);
    try {
      if (await onKeep(diff.keep_token)) setExpanded(false);
    } finally {
      setWriting(false);
    }
  };

  return (
    <div className="@container rounded-xl border border-warn/25 bg-warn/8 px-3 py-2 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1.5">
        <span className="inline-flex min-w-0 items-center gap-1.5 font-medium wrap-anywhere">
          <Clock aria-hidden className="size-3.5 shrink-0 text-warn" />
          {title}
        </span>
        {diff && (
          <div className="ml-auto flex max-w-full flex-wrap items-center justify-end gap-1 @max-[280px]:basis-full">
            <Button size="xs" variant="ghost" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
              className="h-auto min-h-6 max-w-full rounded-full whitespace-normal text-muted-foreground wrap-anywhere">
              {t("shots_changes")}
              <ChevronDown aria-hidden className={expanded ? "rotate-180" : undefined} />
            </Button>
            {diff.keep_token && (
              <Button size="xs" variant="outline" disabled={keepDisabled} onClick={() => void keep()}
                title={hint} aria-describedby={dirty ? hintId : undefined}
                className="h-auto min-h-6 max-w-full whitespace-normal wrap-anywhere">
                {t("shots_keep")}
              </Button>
            )}
          </div>
        )}
      </div>
      {expanded && diff && <BasisComparison project={project} name={name} diff={diff} reason={title} />}
      {dirty && (diff?.keep_token || expanded) && (
        <p id={hintId} className="mt-1.5 text-muted-foreground">{expanded ? t("shots_keep_draft") : hint}</p>
      )}
    </div>
  );
}

function BasisComparison({ project, name, diff, reason }: {
  project: string;
  name: string;
  diff: Partial<StaleBasisDiff>;
  reason: string;
}) {
  const { t } = useTranslation("assets");
  const [preview, setPreview] = useState(false);
  const { snapshot, keep_token: token, previous_text, current_text } = diff;
  return (
    <div className="mt-2 space-y-2 wrap-anywhere">
      <DescriptionDiff before={previous_text} after={current_text} reason={reason} />
      {snapshot && (
        <button type="button" className="focus-ring block overflow-hidden rounded-lg" onClick={() => setPreview(true)}
          aria-label={t("view_image", { name })}>
          <img src={API.getFileUrl(project, snapshot, token ?? null, { width: 160 })} alt={name}
            className="surface-media h-12 w-20 object-contain" />
        </button>
      )}
      {snapshot && preview && <AssetImageDialog src={API.getFileUrl(project, snapshot, token ?? null)}
        title={name} alt={name} onClose={() => setPreview(false)} />}
    </div>
  );
}

const DescriptionDiff = memo(function DescriptionDiff({ before, after, reason }: {
  reason: string;
  before?: string | null;
  after?: string | null;
}) {
  const { t, i18n } = useTranslation("dashboard");
  if (before?.trim() && before === after) return <p>{t("shots_text_unchanged", { reason })}</p>;
  const diff = before?.trim() && after?.trim() ? diffWords(before, after, i18n.language) : null;
  return (
    <div className="rounded-lg bg-background/80 p-2.5 leading-relaxed whitespace-pre-wrap ring-1 ring-border/50">
      {diff && diff.changed <= 0.75 ? diff.parts.map(({ kind, text }, index) => {
        if (kind === "delete") return <del key={index} className="rounded bg-destructive/10 text-destructive line-through">{text}</del>;
        if (kind === "insert") return <ins key={index} className="rounded bg-good/10 font-medium text-good no-underline">{text}</ins>;
        return text;
      }) : (
        <dl>
          <dt className="font-medium">{t("shots_generated_prompt")}</dt>
          <dd className="text-muted-foreground">{before?.trim() ? before : "—"}</dd>
          <dt className="mt-2 font-medium">{t("shots_current_prompt")}</dt>
          <dd>{after?.trim() ? after : "—"}</dd>
        </dl>
      )}
    </div>
  );
});
