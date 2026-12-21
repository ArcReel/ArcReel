import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { getDesktopHost } from "./host";

type Props = { desktop: NonNullable<ReturnType<typeof getDesktopHost>> };

export function RevealFile({ desktop, path }: Props & { path: string }) {
  const { t } = useTranslation("dashboard");
  const [failed, setFailed] = useState(false);
  return (
    <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
      <span className="break-all">{path}</span>
      {desktop.capabilities.revealFile && <Button variant="outline" size="sm"
        onClick={() => void desktop.fs.revealInFileManager(path).then(ok => setFailed(!ok))}>
        {t(desktop.os === "darwin" ? "desktop_finder" : "desktop_explorer")}
      </Button>}
      {failed && <span role="alert">{t("desktop_folder_error")}</span>}
    </div>
  );
}
