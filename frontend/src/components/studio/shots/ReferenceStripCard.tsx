import { useState } from "react";
import { AlertTriangle, ImageOff, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { assetColor, type MentionKind } from "@/utils/asset-colors";
import { useProjectsStore } from "@/stores/projects-store";
import { buildProjectThumbnailPreview, ThumbnailPreviewButton } from "@/components/shared/media/ThumbnailPreview";
import { TruncatedText } from "@/components/shared/TruncatedText";

type ReferenceItemVariant = "ready" | "muted" | "missing" | "unknown";

const REFERENCE_ITEM_STYLES: Record<
  ReferenceItemVariant,
  {
    cardClass: string;
    placeholderClass: string;
    statusClass: string;
    nameClass: string;
    statusKey: "reference_editor_current_ref_unregistered" | "reference_editor_current_ref_no_image" | null;
  }
> = {
  ready: {
    cardClass: "border-border/60",
    placeholderClass: "",
    statusClass: "",
    nameClass: "text-foreground",
    statusKey: null,
  },
  muted: {
    cardClass: "border-border/60",
    placeholderClass: "border-border/60 bg-muted/40 text-muted-foreground",
    statusClass: "text-muted-foreground",
    nameClass: "text-foreground",
    statusKey: null,
  },
  missing: {
    cardClass: "border-warn/30 bg-warn/5",
    placeholderClass: "border-warn/40 bg-warn/10 text-warn",
    statusClass: "text-warn",
    nameClass: "text-foreground",
    statusKey: "reference_editor_current_ref_no_image",
  },
  unknown: {
    cardClass: "border-destructive/30 bg-destructive/5",
    placeholderClass: "border-destructive/40 bg-destructive/10 text-destructive",
    statusClass: "text-destructive",
    nameClass: "text-destructive",
    statusKey: "reference_editor_current_ref_unregistered",
  },
};

export function ReferenceStripCard({
  item,
  projectName,
  status,
  muted,
  renderName,
  remove,
  disabled,
  picker,
}: {
  picker?: React.ReactNode;
  item: {
    index?: number;
    displayName: string;
    kind: MentionKind | "material" | "continuity";
    imagePath: string | null;
  };
  projectName: string;
  status?: string;
  muted?: boolean;
  renderName?: (label: React.ReactNode) => React.ReactNode;
  remove?: { label: string; action: () => void };
  disabled?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const [errorKey, setErrorKey] = useState<string | null>(null);
  const fingerprint = useProjectsStore(s => item.imagePath ? s.getAssetFingerprint(item.imagePath) : null);
  const border = item.kind === "material" || item.kind === "continuity" ? "border-border" : assetColor(item.kind).borderClass;
  const currentKey = item.imagePath ? `${item.imagePath}#${fingerprint ?? ""}` : null;
  const variant: ReferenceItemVariant =
    item.kind === "unknown"
      ? "unknown"
      : item.imagePath && errorKey !== currentKey
        ? "ready"
        : muted
          ? "muted"
          : "missing";
  const styles = REFERENCE_ITEM_STYLES[variant];
  const indexLabel = item.index && t("reference_editor_current_ref_index", { index: item.index });
  const label = <TruncatedText text={item.displayName} focusable={!renderName} className={cn("max-w-28 text-xs font-medium", styles.nameClass)} />;
  const previewItem =
    variant === "ready" && item.imagePath
      ? buildProjectThumbnailPreview({
          projectName,
          path: item.imagePath,
          fingerprint,
          title: indexLabel ? `${indexLabel} · ${item.displayName}` : item.displayName,
        })
      : null;

  return (
    <li
      className={cn(
        "flex max-w-full items-center gap-1.5 rounded-lg border bg-card py-1 pr-2.5 pl-1 shadow-2xs dark:bg-background/75",
        styles.cardClass,
        remove && "pr-0.5",
      )}
    >
      {previewItem ? (
        <ThumbnailPreviewButton
          item={previewItem}
          className={cn(
            "size-6 shrink-0 overflow-hidden rounded-[5px] border hover:ring-2 hover:ring-ring",
            border,
          )}
        >
          <img
            src={previewItem.thumbSrc}
            alt={item.displayName}
            loading="lazy"
            decoding="async"
            onError={() => setErrorKey(currentKey)}
            className="size-full object-cover"
          />
        </ThumbnailPreviewButton>
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            "flex size-6 shrink-0 items-center justify-center rounded-[5px] border border-dashed",
            styles.placeholderClass,
          )}
        >
          {variant === "unknown" ? <AlertTriangle className="size-3" /> : <ImageOff className="size-3" />}
        </span>
      )}
      <div className="flex min-w-0 items-center gap-1.5 text-xs">
        {indexLabel && <span className="num shrink-0 text-[11px] font-medium text-muted-foreground">{indexLabel}</span>}
        {renderName ? renderName(label) : label}
        {(status || styles.statusKey) && (
          <span role="status" className={cn("text-[11px] font-medium", styles.statusClass)}>{status ?? (styles.statusKey && t(styles.statusKey))}</span>
        )}
      </div>
      {picker}
      {remove && <Button variant="ghost" size="icon-xs" className="shrink-0 rounded-full text-muted-foreground"
        disabled={disabled} aria-label={remove.label} onClick={remove.action}><X /></Button>}
    </li>
  );
}
