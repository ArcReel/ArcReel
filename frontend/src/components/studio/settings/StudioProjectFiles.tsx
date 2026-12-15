import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Archive, Loader2, Scissors } from "lucide-react";

import { useProjectExport } from "@/components/layout/useProjectExport";
import { SettingsBlock } from "@/components/pages/project-settings/SettingsBlock";
import { FileView, type OpenFileOwner } from "@/components/pages/project-settings/files/FileView";
import { Button } from "@/components/ui/button";
import type { FileViewOwner } from "@/types";

import { useStudio, useStudioProject } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { parseStudioLocation, resolveStudioFocus, STUDIO_ASSET_TYPES, type StudioLocation } from "../studio-location";

/** 文件所属对象 → 新工作台位置。无法定位（缺集号、缺对象）时返回 null，不提供按钮。 */
function fileOwnerLocation(
  owner: FileViewOwner,
  current: StudioLocation,
): StudioLocation | null {
  const workbench = (episode: number | null, stage: StudioLocation["stage"], selection: StudioLocation["selection"]) =>
    ({ ...current, view: "workbench", settingsTab: null, episode, stage, selection }) satisfies StudioLocation;
  const settings = (tab: string) => ({ ...current, view: "settings", settingsTab: tab }) satisfies StudioLocation;
  switch (owner.kind) {
    case "asset": {
      const type = STUDIO_ASSET_TYPES.find((value) => value === owner.asset_type);
      return type && owner.id ? resolveStudioFocus({ kind: "asset", asset_type: type, asset_id: owner.id }, current) : null;
    }
    case "segment":
    case "reference_unit":
      return owner.episode !== undefined && owner.id
        ? workbench(owner.episode, "shots", { kind: "shot", shot_id: owner.id })
        : null;
    case "grid":
      return owner.episode !== undefined ? workbench(owner.episode, "shots", null) : null;
    case "episode":
      return owner.episode !== undefined ? workbench(owner.episode, "script", null) : null;
    case "timeline":
      return owner.episode !== undefined && owner.id
        ? workbench(owner.episode, "edit", { kind: "timeline", timeline_id: owner.id })
        : null;
    case "source":
      return owner.episode ? workbench(owner.episode, "script", null) : { ...current, view: "source", episode: null, settingsTab: null };
    case "memory":
      return { ...settings("memory"), memoryFile: owner.id };
    case "project":
      return settings("basics");
  }
}

/** 文件与备份：导出备份、三种找回方式的区分，以及项目文件与回收站。 */
export function StudioProjectFiles() {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const project = useStudioProject();
  const firstEpisode = project?.episodes[0]?.episode ?? null;
  const lastHref = useStudioStore((state) => state.lastWorkbenchHref);
  const last = lastHref ? new URL(lastHref, "http://studio.invalid") : null;
  const origin = last && parseStudioLocation(last.pathname, last.search);
  const fromProject = origin?.project === location.project ? origin : null;
  const episode = project?.episodes.find((entry) => entry.episode === fromProject?.episode)?.episode ?? firstEpisode;
  const projectExport = useProjectExport();
  const exporting = projectExport.isExporting(location.project);

  const openOwner = useCallback<OpenFileOwner>(
    (owner) => {
      const next = fileOwnerLocation(owner, location);
      return next ? () => go(next) : null;
    },
    [go, location],
  );

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="flex max-w-190 shrink-0 flex-col gap-6 p-6">
        <SettingsBlock title={t("project_settings_backup_title")} description={t("project_settings_backup_desc")}>
          <div className="flex flex-col items-start gap-3">
            <Button variant="outline" disabled={exporting} onClick={() => projectExport.open(location.project)}>
              {exporting ? (
                <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
              ) : (
                <Archive aria-hidden data-icon="inline-start" />
              )}
              {t("project_settings_backup_export")}
            </Button>
            <div className="flex items-start gap-2 text-sm text-subtle-foreground">
              <Scissors aria-hidden className="mt-0.5 size-4 shrink-0" />
              <div className="flex min-w-0 flex-col items-start gap-1">
                <p>{t("project_settings_backup_renders")}</p>
                {episode !== null && fromProject?.stage !== "edit" ? (
                  <Button
                    variant="link"
                    size="sm"
                    onClick={() =>
                      go({ ...location, view: "workbench", settingsTab: null, episode, stage: "edit", selection: null })
                    }
                  >
                    {t("project_settings_backup_open_edit")}
                  </Button>
                ) : null}
              </div>
            </div>
          </div>
        </SettingsBlock>
        <SettingsBlock title={t("project_settings_recovery_title")}>
          <ul className="flex list-disc flex-col gap-1.5 pl-5 text-sm text-subtle-foreground">
            <li>{t("project_settings_recovery_files")}</li>
            <li>{t("project_settings_recovery_project")}</li>
            <li>{t("project_settings_recovery_reimport")}</li>
          </ul>
        </SettingsBlock>
      </div>
      <div className="flex min-h-[32rem] flex-1 flex-col border-t border-border">
        <FileView projectName={location.project} openOwner={openOwner} />
      </div>
      {projectExport.element}
    </div>
  );
}
