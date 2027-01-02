import { createRoot } from "react-dom/client";
import { AppRoutes, preloadInitialRoute } from "./router";
import { useAuthStore } from "@/stores/auth-store";
import { i18nReady } from "@/i18n";
import { BRAND, BRAND_DOCUMENT_TITLE } from "@/branding";
import { TooltipProvider } from "@/components/ui/tooltip";
import { initTheme } from "@/theme";

import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "@fontsource/instrument-serif/400.css";
import "@fontsource/instrument-serif/400-italic.css";

import "./index.css";

document.title = BRAND_DOCUMENT_TITLE;
const metaDescription = document.querySelector<HTMLMetaElement>('meta[name="description"]');
if (metaDescription) {
  metaDescription.content = BRAND.description;
}

initTheme();

useAuthStore.getState().initialize();
preloadInitialRoute(window.location.pathname, window.location.search);

const root = document.getElementById("app-root");
if (root) {
  const app = createRoot(root);
  // 语言包也是异步分块，首屏在它们到达前就占好工作台的位置。
  app.render(<AppRoutes initializing />);
  const render = () =>
    app.render(
      <TooltipProvider>
        <AppRoutes />
      </TooltipProvider>,
    );
  i18nReady.then(render, (err) => {
    console.error("i18n initialization failed", err);
    render();
  });
}
