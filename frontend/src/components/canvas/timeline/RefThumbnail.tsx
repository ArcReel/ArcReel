import { useState } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import {
  buildProjectThumbnailPreview,
  ThumbnailPreviewButton,
} from "@/components/shared/media/ThumbnailPreview";
import { useProjectsStore } from "@/stores/projects-store";
import type { Character, CharacterDerivative, Prop, Scene } from "@/types";
import { type AssetKind, SHEET_FIELD } from "@/types/generation/reference-video";
import { formatReferenceName, referenceInitial, splitDerivativeReference } from "@/utils/reference-mentions";

type ThumbnailAssetKind = Exclude<AssetKind, "product">;
type Asset = Character | CharacterDerivative | Scene | Prop;

interface KindMeta {
  shape: string;
  badgeKey:
    | "segment_refs_badge_character"
    | "segment_refs_badge_scene"
    | "segment_refs_badge_prop";
}

const KIND_META: Record<ThumbnailAssetKind, KindMeta> = {
  character: { shape: "rounded-full", badgeKey: "segment_refs_badge_character" },
  scene: { shape: "rounded-sm", badgeKey: "segment_refs_badge_scene" },
  prop: { shape: "rounded-sm", badgeKey: "segment_refs_badge_prop" },
};

type BadgeKey = KindMeta["badgeKey"] | "segment_refs_badge_character_derivative";

function badgeKeyFor(kind: ThumbnailAssetKind, name: string): BadgeKey {
  if (kind === "character" && splitDerivativeReference(name)[1]) {
    return "segment_refs_badge_character_derivative";
  }
  return KIND_META[kind].badgeKey;
}

function getSheetPath(
  kind: ThumbnailAssetKind,
  asset: Asset | undefined,
): string | undefined {
  if (!asset) return undefined;
  const value = (asset as unknown as Record<string, unknown>)[SHEET_FIELD[kind]];
  return typeof value === "string" ? value : undefined;
}

export function RefThumbnail({
  kind,
  name,
  asset,
  projectName,
}: {
  kind: ThumbnailAssetKind;
  name: string;
  asset: Asset | undefined;
  projectName: string;
}) {
  const { t } = useTranslation("dashboard");
  const sheetPath = getSheetPath(kind, asset);
  const sheetFp = useProjectsStore((s) =>
    sheetPath ? s.getAssetFingerprint(sheetPath) : null,
  );
  const [errorKey, setErrorKey] = useState<string | null>(null);
  const meta = KIND_META[kind];
  const currentKey = sheetPath ? `${sheetPath}#${sheetFp ?? ""}` : null;
  const showImage = !!sheetPath && errorKey !== currentKey;
  const displayName = formatReferenceName(name);

  if (!showImage || !asset) {
    return (
      <span className="relative inline-block">
        <span
          className={cn(
            "flex size-7 items-center justify-center border-2 border-background bg-secondary text-xs font-medium text-subtle-foreground",
            meta.shape,
          )}
        >
          {referenceInitial(name)}
        </span>
      </span>
    );
  }

  const firstLine = asset.description?.split("\n")[0] ?? "";
  const previewItem = buildProjectThumbnailPreview({
    projectName,
    path: sheetPath,
    fingerprint: sheetFp,
    title: displayName,
    badge: t(badgeKeyFor(kind, name)),
    description: firstLine || undefined,
  });

  return (
    <ThumbnailPreviewButton
      item={previewItem}
      stopPropagation
      className={cn(
        "pointer-events-auto relative inline-block size-7 overflow-hidden border-2 border-background hover:ring-2 hover:ring-ring",
        meta.shape,
      )}
    >
      <img
        src={previewItem.thumbSrc}
        alt={displayName}
        loading="lazy"
        decoding="async"
        className="size-full object-cover"
        onError={() => setErrorKey(currentKey)}
      />
    </ThumbnailPreviewButton>
  );
}
