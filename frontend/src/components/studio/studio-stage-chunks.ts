import { lazyNamed } from "@/utils/lazy-component";
import type { StudioLocation, StudioStage } from "./studio-location";

export const StudioProjectSettings = lazyNamed(() => import("./settings/StudioProjectSettings"), "default", {
  reloadKey: "StudioProjectSettings",
});
export const StudioProjectSource = lazyNamed(() => import("./StudioProjectSource"), "default", {
  reloadKey: "StudioProjectSource",
});
export const MaterialLibrary = lazyNamed(() => import("./materials/MaterialLibrary"), "MaterialLibrary");
export const AssetWorkspace = lazyNamed(() => import("./assets/AssetWorkspace"), "AssetWorkspace");
export const ScriptWorkspace = lazyNamed(() => import("./script/ScriptWorkspace"), "ScriptWorkspace");
export const ShotsWorkspace = lazyNamed(() => import("./shots/ShotsWorkspace"), "ShotsWorkspace");
export const EditWorkspace = lazyNamed(() => import("./edit/EditWorkspace"), "EditWorkspace");
export const AgentPanelContent = lazyNamed(() => import("./AgentPanelContent"), "AgentPanelContent");

export const warmProjectSettings = StudioProjectSettings.preload;
export const warmAgentPanel = AgentPanelContent.preload;

export function warmStudioStage(stage: StudioStage) {
  if (stage === "script") ScriptWorkspace.preload();
  else if (stage === "shots") ShotsWorkspace.preload();
  else EditWorkspace.preload();
}

export function warmStudioView(view: Exclude<StudioLocation["view"], "workbench">) {
  if (view === "source") StudioProjectSource.preload();
  else if (view === "assets") AssetWorkspace.preload();
  else if (view === "materials") MaterialLibrary.preload();
  else StudioProjectSettings.preload();
}
