import { RefThumbnail } from "./RefThumbnail";
import type { Prop, Scene } from "@/types";
import type { AssetKind } from "@/types/generation/reference-video";

interface ClueStackProps {
  sceneNames: string[];
  propNames: string[];
  scenes: Record<string, Scene>;
  props: Record<string, Prop>;
  projectName: string;
  maxShow?: number;
}

export function ClueStack({
  sceneNames,
  propNames,
  scenes,
  props,
  projectName,
  maxShow = 4,
}: ClueStackProps) {
  const all: Array<{
    kind: Extract<AssetKind, "scene" | "prop">;
    name: string;
    asset: Scene | Prop | undefined;
  }> = [
    ...sceneNames.map((name) => ({ kind: "scene" as const, name, asset: scenes[name] })),
    ...propNames.map((name) => ({ kind: "prop" as const, name, asset: props[name] })),
  ];

  if (all.length === 0) return null;

  const visible = all.slice(0, maxShow);
  const overflow = all.length - maxShow;

  return (
    <div className="flex items-center gap-1">
      {visible.map(({ kind, name, asset }) => (
        <RefThumbnail
          key={`${kind}-${name}`}
          kind={kind}
          name={name}
          asset={asset}
          projectName={projectName}
        />
      ))}
      {overflow > 0 && (
        <span className="flex h-7 w-7 items-center justify-center rounded-sm border-2 border-background bg-sidebar text-xs font-semibold text-subtle-foreground">
          +{overflow}
        </span>
      )}
    </div>
  );
}
