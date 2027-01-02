import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { API } from "@/api";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { errMsg } from "@/utils/async";
import type { AssetRegenerationImpact, AssetSheetStatusRow, AssetSheetType } from "@/types";

type ImpactState =
  | { phase: "closed" }
  | { phase: "checking" }
  | { phase: "loading" }
  | { phase: "ready"; impact: AssetRegenerationImpact }
  | { phase: "failed"; message: string };

export interface StaleConfirmOptions {
  willBeStale?: boolean;
}

export function useStaleRegenerateConfirm({
  projectName,
  assetType,
  name,
  derivativeName,
  status,
  hasSheet, imageUrl, saved, draft, original,
}: {
  projectName: string;
  assetType: AssetSheetType;
  name: string;
  derivativeName?: string;
  status: AssetSheetStatusRow | undefined;
  hasSheet: boolean; imageUrl: string | null; saved: string; draft: string; original?: string;
}): {
  confirm: (options?: StaleConfirmOptions) => Promise<boolean>;
  dialog: ReactNode;
} {
  const { t } = useTranslation(["assets", "common"]);
  const [state, setState] = useState<ImpactState>({ phase: "closed" });
  const pendingRef = useRef<{ resolve: (ok: boolean) => void; controller: AbortController } | null>(null);

  const settle = useCallback((ok: boolean) => {
    const pending = pendingRef.current;
    pendingRef.current = null;
    pending?.controller.abort();
    setState({ phase: "closed" });
    pending?.resolve(ok);
  }, []);

  useEffect(
    () => () => {
      const pending = pendingRef.current;
      pendingRef.current = null;
      pending?.controller.abort();
      pending?.resolve(false);
    },
    [],
  );

  const confirm = (options?: StaleConfirmOptions): Promise<boolean> => {
    if (!hasSheet) return Promise.resolve(true);
    const previous = pendingRef.current;
    pendingRef.current = null;
    previous?.controller.abort();
    previous?.resolve(false);

    const controller = new AbortController();
    const willBeStale = options?.willBeStale ?? false;
    return new Promise<boolean>((resolve) => {
      pendingRef.current = { resolve, controller };
      setState({ phase: willBeStale || status?.status === "stale" ? "loading" : "checking" });
      API.getAssetRegenerationImpact(projectName, assetType, name, derivativeName, { signal: controller.signal })
        .then((impact) => {
          if (controller.signal.aborted) return;
          if (impact.stale || willBeStale || impact.views) {
            setState({ phase: "ready", impact });
            return;
          }
          settle(true);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setState({ phase: "failed", message: errMsg(err) });
        });
    });
  };

  let description: ReactNode = null;
  if (state.phase === "ready") {
    description = (
      <>
        {t("sheet_regenerate_stale_impact", {
          storyboards: state.impact.storyboards,
          videos: state.impact.videos,
        })}
        {!!state.impact.views && <> {t("views_impact", { n: state.impact.views })}</>}
        {state.impact.derivatives > 0 && <> {t(assetType === "scene" ? "scene_sheet_regenerate_stale_derivatives" : "sheet_regenerate_stale_derivatives", { count: state.impact.derivatives })}</>}
      </>
    );
  } else if (state.phase === "failed") {
    description = t("sheet_regenerate_impact_failed", { message: state.message });
  }

  const previous = original ?? saved;
  const dialog = (
    <AlertDialog
      open={state.phase !== "closed" && state.phase !== "checking"}
      onOpenChange={(next) => {
        if (!next) settle(false);
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("sheet_regenerate_stale_title")}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody tabIndex={0} role="region" aria-label={t("sheet_regenerate_stale_title")}>
          {state.phase === "loading" ? <AssetRowsSkeleton /> : (
            <AlertDialogDescription className="wrap-break-word">{description}</AlertDialogDescription>
          )}
          {state.phase === "ready" && <div className="mt-3 flex items-start gap-3 rounded-xl bg-muted p-3">
            {imageUrl && <img src={imageUrl} alt={t("asset_image_alt", { name })} className="w-1/3 rounded-lg object-contain" />}
            <div className="min-w-0 space-y-2 text-sm whitespace-pre-wrap wrap-anywhere">
              {previous !== draft && <del className="block text-muted-foreground">{previous}</del>}
              <ins className="block no-underline">{draft}</ins>
            </div>
          </div>}
        </AlertDialogBody>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction disabled={state.phase === "loading"} onClick={() => settle(true)}>
            {t("sheet_regenerate_confirm")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );

  return { confirm, dialog };
}
