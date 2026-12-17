import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import { ObjectStorageBlock } from "./ObjectStorageBlock";
import { PublicBaseUrlBlock } from "./PublicBaseUrlBlock";

/** 通用页的媒体存储分组：对象存储连接与迁移、外部取图用的实例公网地址。 */
export function MediaStorageSection() {
  const { t } = useTranslation("dashboard");
  const [publicBaseUrlRefreshNonce, setPublicBaseUrlRefreshNonce] = useState(0);
  const refreshPublicBaseUrl = useCallback(() => {
    setPublicBaseUrlRefreshNonce((prev) => prev + 1);
  }, []);
  return (
    <div className="flex flex-col gap-6">
      <div className="flex min-w-0 flex-col gap-1">
        <h3 className="text-base font-semibold tracking-tight">{t("settings_media_storage")}</h3>
        <p className="max-w-[40em] text-sm text-muted-foreground">{t("media_storage_section_desc")}</p>
      </div>

      <ObjectStorageBlock onConnectionChanged={refreshPublicBaseUrl} />
      <PublicBaseUrlBlock refreshNonce={publicBaseUrlRefreshNonce} />
    </div>
  );
}
