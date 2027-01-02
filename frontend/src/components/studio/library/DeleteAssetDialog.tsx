import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { ConfirmDeleteDialog, useRetainedValue } from "@/components/shared/ConfirmDeleteDialog";
import { errMsg } from "@/utils/async";
import type { Asset } from "@/types/assets/asset";

export function DeleteAssetDialog({
  asset,
  onClose,
  onDeleted,
}: {
  asset: Asset | null;
  onClose: () => void;
  onDeleted: (asset: Asset) => void;
}) {
  const { t } = useTranslation("assets");
  const shown = useRetainedValue(asset);

  return (
    <ConfirmDeleteDialog
      open={asset !== null}
      title={t("delete_title", { type: shown ? t(`type.${shown.type}`) : "", name: shown?.name ?? "" })}
      description={t(shown?.audio_path ? "delete_description_with_audio" : "delete_description")}
      confirmLabel={t("delete")}
      formatError={(err) => t("delete_failed", { message: errMsg(err) })}
      onClose={onClose}
      onConfirm={async () => {
        if (!shown) return;
        await API.deleteAsset(shown.id);
        onDeleted(shown);
        onClose();
      }}
    />
  );
}
