import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type { CustomEndpointInfo } from "@/types";

export function notifySavedEndpoint(
  record: CustomEndpointInfo,
  available: boolean,
  open: () => void,
  sessionVersion: number,
  refresh = () => useEndpointCatalogStore.getState().refreshAfterWrite(record.key),
) {
  const current = () => sessionVersion === useAuthStore.getState().sessionVersion;
  if (!current()) return;
  const { pushNotification, removeWorkspaceNotification } = useAppStore.getState();
  const retry = async () => {
    if (!current()) return;
    removeWorkspaceNotification(id);
    const loaded = await refresh();
    notifySavedEndpoint(record, loaded, open, sessionVersion, refresh);
  };
  const message = record.kind === "comfyui"
    ? available ? "dashboard:provider_workflow_loaded" : "dashboard:provider_workflow_load_failed"
    : available ? "dashboard:ce_import_loaded" : "dashboard:ce_import_load_failed";
  const id = pushNotification(i18n.t(message, { name: record.display_name, key: record.key }), available ? "success" : "warning", {
    scope: "global",
    action: available
      ? { label: i18n.t("dashboard:market_open_endpoint"), onClick: () => { if (current()) open(); } }
      : { label: i18n.t("common:retry"), onClick: () => void retry() },
  });
}
