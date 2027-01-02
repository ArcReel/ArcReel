import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS, ROUTE_APP_STUDIO } from "@/app-routes";
import { lazyNamed } from "@/utils/lazy-component";

export const LoginPage = lazyNamed(() => import("@/components/studio/auth/LoginPage"), "LoginPage");
export const SystemSettingsLayout = lazyNamed(() => import("@/components/studio/system-settings/SystemSettingsLayout"), "SystemSettingsLayout");
export const StudioLobby = lazyNamed(() => import("@/components/studio/StudioLobby"), "StudioLobby");
export const LibraryPage = lazyNamed(() => import("@/components/studio/library/LibraryPage"), "LibraryPage");

export function preloadGlobalRoute(path: string) {
  if (path === ROUTE_APP_STUDIO) StudioLobby.preload();
  if (path === ROUTE_APP_ASSETS) LibraryPage.preload();
  if (path === ROUTE_APP_SETTINGS) SystemSettingsLayout.preload();
}
