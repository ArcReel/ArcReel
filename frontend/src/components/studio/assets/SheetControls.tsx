import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import type { AssetSheetType, ImageOverrides, DerivativeOwnerType } from "@/types";
import { errMsg } from "@/utils/async";
import { CandidateCount, CandidateEstimate } from "../shared/CandidateControls";
import { TargetOverrideControls } from "../shared/TargetOverrideControls";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudioProject } from "../studio-context";
import { updateAssetFields } from "./model/asset-editor-model";
import { useTrackWrite } from "./model/useAssetWrites";

export function SheetControls({ project, type, name, derivative, value, disabled, count, change, references, price }: {
  project: string; name: string; value: ImageOverrides;
  price: string; disabled: boolean; count: number; change: (n: number) => void; references: boolean;
} & ({ type: AssetSheetType; derivative?: undefined } | { type: DerivativeOwnerType; derivative: string })) {
  const { t } = useTranslation("assets");
  const data = useStudioProject();
  const config = useMediaModelConfig(name);
  const track = useTrackWrite();
  const save = async (fields: ImageOverrides) => {
    try {
      if (derivative !== undefined) await API.updateAssetDerivative(project, type, name, derivative, fields);
      else await updateAssetFields(project, type, name, fields);
      await refreshAfterWrite(project, t);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    }
  };
  return <div className="flex flex-wrap items-center gap-1.5">
    {config && <TargetOverrideControls media="image" value={value} project={data} options={config.options}
      defaultModel={defaultMediaModel("image", data, config.settings, false, references)}
      disabled={disabled} patch={fields => void track(save(fields))} />}
    <CandidateCount count={count} change={change} disabled={disabled} />
    {count > 1 && price && <CandidateEstimate targets={1} count={count} calls={count} cost={price} />}
  </div>;
}
