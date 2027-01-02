import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, History, Loader2, Trash2 } from "lucide-react";
import { cn } from "cn";
import { API, type VersionInfo } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { ViewSlot } from "@/types/assets/asset-sheet";
import { errMsg } from "@/utils/async";
import { dismissOnEscape, dismissOnFocusLeave } from "@/utils/inline-confirm";
import { groupedVersions, GroupHeading, VersionButtons } from "../shared/CandidateVersions";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { type useVersions, VersionReadFailure, versionUrl } from "../shared/versions";
import { ImageComparison } from "../shots/ShotViewer";
import { isAssetBusy } from "./model/assetBusyGuard";
import { useTrackWrite } from "./model/useAssetWrites";

function InlineDeleteButton({
  version,
  blocked,
  deleting,
  onConfirm,
}: {
  version: number;
  blocked: boolean;
  deleting: boolean;
  onConfirm: () => Promise<void>;
}) {
  const { t } = useTranslation("dashboard");
  const [confirming, setConfirming] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef(false);

  useEffect(() => {
    if (confirming) confirmRef.current?.focus();
    else if (returnFocusRef.current) {
      returnFocusRef.current = false;
      triggerRef.current?.focus();
    }
  }, [confirming]);

  const dismiss = (returnFocus: boolean) => {
    if (deleting) return;
    returnFocusRef.current = returnFocus;
    setConfirming(false);
  };

  if (confirming) {
    return (
      <Button
        ref={confirmRef}
        variant="destructive"
        size="xs"
        aria-label={t("version_delete_confirm_label", { version })}
        disabled={deleting || blocked}
        onBlur={(event) => dismissOnFocusLeave(event, dismiss)}
        onKeyDown={(event) => dismissOnEscape(event, dismiss)}
        onClick={(event) => {
          if (event.detail > 1) return;
          void onConfirm().finally(() => {
            returnFocusRef.current = true;
            setConfirming(false);
          });
        }}
      >
        {deleting ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
        {t("version_delete_confirm")}
      </Button>
    );
  }

  const label = t("version_delete_label", { version });
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            ref={triggerRef}
            variant="ghost"
            size="icon-xs"
            aria-label={label}
            disabled={blocked}
            onClick={() => setConfirming(true)}
          />
        }
      >
        <Trash2 aria-hidden />
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

export function useViewVersionActions(
  projectName: string,
  ownerName: string,
  resourceId: string,
  history: ReturnType<typeof useVersions>,
  busy: boolean,
) {
  const { t } = useTranslation("dashboard");
  const [writing, setWriting] = useState(false);
  const track = useTrackWrite();
  const toast = useAppStore.getState().pushToast;

  const write = async (info: VersionInfo, action: "switch" | "delete") => {
    if (busy || writing || info.is_current) return;
    if (isAssetBusy("image", "character", projectName, ownerName)) {
      toast(t(action === "switch" ? "version_restore_busy_hint" : "version_delete_busy_hint"), "error");
      return;
    }
    const { version, file } = info;
    setWriting(true);
    try {
      if (action === "switch") {
        const result = await API.restoreVersion(projectName, "character_views", resourceId, version);
        if (result.asset_fingerprints) useProjectsStore.getState().updateAssetFingerprints(result.asset_fingerprints);
        await refreshAfterWrite(projectName, t);
      } else if (file) {
        const { record } = await API.deleteFileViewEntry(projectName, file);
        toast(t("version_moved_to_trash", { version }), "info", {
          action: {
            label: t("trash_restore"),
            onClick: () => {
              void API.restoreTrashRecord(projectName, record.id)
                .then(history.refresh)
                .catch((error: unknown) => toast(t("trash_action_failed", { message: errMsg(error) }), "error"))
                .finally(() => useAppStore.getState().invalidateTrash());
            },
          },
        });
        useAppStore.getState().invalidateTrash();
      }
    } catch (error) {
      toast(
        t(action === "switch" ? "switch_version_failed" : "version_delete_failed", {
          version,
          message: errMsg(error),
        }),
        "error",
      );
    } finally {
      history.refresh();
      setWriting(false);
    }
  };

  return {
    writing,
    restore: (info: VersionInfo) => track(write(info, "switch")),
    remove: (info: VersionInfo) => track(write(info, "delete")),
  };
}

export function AssetViewVersionPopover({
  projectName,
  ownerName,
  slot,
  caption,
  resourceId,
  history,
  busy,
  className,
}: {
  projectName: string;
  ownerName: string;
  slot: ViewSlot;
  caption: string;
  resourceId: string;
  history: ReturnType<typeof useVersions>;
  busy: boolean;
  className?: string;
}) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const [open, setOpen] = useState(false);
  const [comparison, setComparison] = useState<string>();
  const list = history.list ?? [];
  const total = list.length;
  const current = list.find((v) => v.is_current);
  const { writing, restore, remove } = useViewVersionActions(projectName, ownerName, resourceId, history, busy);
  const blocked = (info: VersionInfo) => busy || writing || info.is_current || info.restorable === false;

  if (total === 0 && !history.retry) return null;

  const triggerText = current
    ? total > 1
      ? `v${current.version}/${total}`
      : `v${current.version}`
    : t("assets:sheet_version_total", { n: total });

  return (
    <>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          render={
            <Button
              data-testid={`asset-view-versions-${slot}`}
              variant="ghost"
              size="xs"
              className={cn(
                "h-5 shrink-0 gap-0.5 px-1.5 font-mono text-[11px] tabular-nums",
                open ? "bg-background text-primary ring-1 ring-primary/40" : "text-foreground/85",
                className,
              )}
              aria-label={`${caption} · ${t("assets:gallery_menu_versions")}`}
            />
          }
        >
          {!current && <History aria-hidden className="size-3" />}
          <span>{triggerText}</span>
          <ChevronDown
            aria-hidden
            className={cn("size-3 transition-transform duration-150 ease-out", open && "rotate-180")}
          />
        </PopoverTrigger>
        <PopoverContent side="top" align="end" className="glass-surface w-80 overflow-hidden rounded-2xl">
          <div className="flex items-center justify-between gap-2">
            <b className="truncate text-sm">
              {caption} · {t("dashboard:history_versions")}
            </b>
            {total > 0 && (
              <span className="shrink-0 font-mono text-xs text-muted-foreground tabular-nums">
                {t("assets:sheet_version_total", { n: total })}
              </span>
            )}
          </div>
          <div className="max-h-72 space-y-1.5 overflow-y-auto pr-0.5">
            {history.retry && <VersionReadFailure retry={history.retry} />}
            {!history.retry && total === 0 && (
              <p className="py-2 text-xs text-muted-foreground">{t("assets:views_empty_history")}</p>
            )}
            {groupedVersions(list).map((group) => (
              <div key={group[0].candidate_group_id || group[0].version} className="space-y-1">
                <GroupHeading
                  group={group}
                  compare={(id) => {
                    setOpen(false);
                    setComparison(id);
                  }}
                />
                {group.map((v) => {
                  const thumb = v.file
                    ? API.getFileUrl(projectName, v.file, v.version, { width: 160 })
                    : v.file_url;
                  const note =
                    v.prompt ||
                    t(v.source === "manual_upload" ? "dashboard:version_manual_upload" : "dashboard:version_no_notes");
                  return (
                    <div
                      key={v.version}
                      className={cn(
                        "group/version rounded-xl border border-transparent p-1 transition-colors duration-150",
                        v.is_current ? "border-primary/25 bg-primary/8" : "hover:bg-accent/70",
                      )}
                    >
                      <div className="flex items-start gap-2.5">
                        <button
                          type="button"
                          disabled={blocked(v)}
                          aria-current={v.is_current}
                          className="focus-ring flex min-w-0 flex-1 items-start gap-2.5 rounded-lg p-0.5 text-left disabled:cursor-default"
                          onClick={() => {
                            setOpen(false);
                            void restore(v);
                          }}
                        >
                          <span className="surface-media aspect-[3/4] w-10 shrink-0 overflow-hidden rounded-md border bg-muted">
                            {thumb && (
                              <img src={thumb} alt="" loading="lazy" className="size-full object-contain" />
                            )}
                          </span>
                          <span className="min-w-0 flex-1 space-y-0.5">
                            <span className="flex flex-wrap items-center gap-1.5">
                              <b className="font-mono text-xs tabular-nums">
                                v{v.version}
                                {v.is_current ? ` · ${t("dashboard:shots_viewer_current")}` : ""}
                              </b>
                              <MediaScoreBadge
                                evaluation={v.evaluation}
                                pending={v.evaluation_state === "pending"}
                              />
                            </span>
                            <span className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground tabular-nums">
                              <time>{new Date(v.created_at).toLocaleString()}</time>
                              {v.source === "image_edit" && (
                                <span className="rounded bg-muted px-1 py-0.2">
                                  {t("dashboard:version_image_edit_badge")}
                                </span>
                              )}
                            </span>
                            <span className="block truncate text-xs text-muted-foreground">{note}</span>
                          </span>
                        </button>
                        <div className="flex shrink-0 flex-col items-end gap-0.5">
                          <div className="flex items-center">
                            <VersionButtons
                              compact
                              project={projectName}
                              resource="character_views"
                              id={resourceId}
                              info={v}
                            />
                            {!v.is_current && v.file && (
                              <InlineDeleteButton
                                version={v.version}
                                blocked={busy || writing}
                                deleting={writing}
                                onConfirm={() => remove(v)}
                              />
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
          {total >= 2 && (
            <Button
              variant="ghost"
              size="sm"
              className="w-full"
              onClick={() => {
                setOpen(false);
                setComparison("");
              }}
            >
              {t("dashboard:shots_compare_in_viewer")}
            </Button>
          )}
        </PopoverContent>
      </Popover>
      {comparison !== undefined && (
        <ImageComparison
          project={projectName}
          resource="character_views"
          id={resourceId}
          list={list}
          initialGroup={comparison}
          onClose={() => setComparison(undefined)}
          blocked={(info) => busy || writing || info.is_current}
          restore={(info) => restore(info)}
        />
      )}
    </>
  );
}

export function AssetViewLightbox({
  open,
  onClose,
  projectName,
  ownerName,
  caption,
  resourceId,
  fallbackSrc,
  history,
  busy,
}: {
  open: boolean;
  onClose: () => void;
  projectName: string;
  ownerName: string;
  caption: string;
  resourceId: string;
  fallbackSrc: string | null;
  history: ReturnType<typeof useVersions>;
  busy: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const list = history.list ?? [];
  const current = list.find((v) => v.is_current);
  const [selectedVersion, setSelectedVersion] = useState<number>();
  const activeVersion =
    selectedVersion !== undefined ? list.find((v) => v.version === selectedVersion) ?? current : current;
  const { writing, restore } = useViewVersionActions(projectName, ownerName, resourceId, history, busy);
  const src = activeVersion ? (versionUrl(projectName, activeVersion) ?? fallbackSrc) : fallbackSrc;

  return (
    <Dialog
      open={open && !!src}
      onOpenChange={(next) => {
        if (!next) {
          setSelectedVersion(undefined);
          onClose();
        }
      }}
    >
      <DialogContent size="xl" className="dark">
        <DialogHeader>
          <div className="flex flex-wrap items-center justify-between gap-2 pr-6">
            <div className="flex flex-wrap items-center gap-2">
              <DialogTitle>{caption}</DialogTitle>
              {activeVersion && (
                <MediaScoreBadge
                  evaluation={activeVersion.evaluation}
                  pending={activeVersion.evaluation_state === "pending"}
                />
              )}
            </div>
            {list.length > 1 && (
              <div className="flex flex-wrap items-center gap-1">
                {list.map((v) => (
                  <Button
                    key={v.version}
                    size="xs"
                    variant={activeVersion?.version === v.version ? "default" : "outline"}
                    className="font-mono tabular-nums"
                    onClick={() => setSelectedVersion(v.version)}
                  >
                    v{v.version}
                  </Button>
                ))}
                {activeVersion && !activeVersion.is_current && activeVersion.restorable !== false && (
                  <Button
                    size="xs"
                    variant="secondary"
                    disabled={busy || writing}
                    onClick={() =>
                      void restore(activeVersion).then(() => {
                        setSelectedVersion(undefined);
                      })
                    }
                  >
                    {t("switch_to_version")}
                  </Button>
                )}
              </div>
            )}
          </div>
        </DialogHeader>
        <DialogBody>
          {src && (
            <img src={src} alt={caption} className="mx-auto max-h-[70dvh] w-auto max-w-full object-contain" />
          )}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
