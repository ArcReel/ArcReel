import { useTranslation } from "react-i18next";
import { useState } from "react";
import { TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { dismissEvaluation } from "@/api/versions";
import { EvaluationTags } from "../shared/CandidateVersions";
import { VERSION_RESOURCE } from "./model/gallery-model";
import { useAssetEvaluations } from "./useAssetEvaluations";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import type { AssetSheetType, CharacterDerivative } from "@/types";
import { errMsg } from "@/utils/async";
import { CandidateCount, CandidateEstimate } from "../shared/CandidateControls";
import { TargetOverrideControls } from "../shared/TargetOverrideControls";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudioProject } from "../studio-context";
import { updateAssetFields } from "./model/asset-editor-model";
import { useTrackWrite } from "./model/useAssetWrites";

export function SheetControls({ project, type, name, derivative, value, disabled, count, change, references, price }: {
  project: string; type: AssetSheetType; name: string; derivative?: string; value: CharacterDerivative;
  price: string; disabled: boolean; count: number; change: (n: number) => void; references: boolean;
}) {
  const { t } = useTranslation("assets");
  const { t: label } = useTranslation("dashboard");
  const id = derivative ? name + "/" + derivative : name;
  const resource = derivative ? "character_derivatives" : VERSION_RESOURCE[type];
  const flag = useAssetEvaluations(project)?.[id]?.find(item => item.resource_type === resource);
  const [busy, setBusy] = useState(false);
  const dismiss = async () => {
    if (!flag || busy || disabled) return;
    setBusy(true);
    try {
      await dismissEvaluation(project, id, flag);
      await refreshAfterWrite(project, t);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const data = useStudioProject();
  const config = useMediaModelConfig(name);
  const track = useTrackWrite();
  const save = async (fields: Pick<CharacterDerivative, "image_model" | "image_resolution">) => {
    try {
      if (derivative) await API.updateCharacterDerivative(project, name, derivative, fields);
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
    {flag && (flag.evaluation_state === "pending"
      ? <span role="status" className="basis-full text-xs text-muted-foreground">{label("eval_pending")}</span>
      : <div className="flex min-w-0 basis-full flex-wrap items-center gap-1.5 rounded-lg bg-warn/10 px-2 py-1 text-xs">
          <TriangleAlert className="size-3.5 text-warn" aria-hidden />v{flag.version} · <EvaluationTags evaluation={flag} />
          <Button size="xs" variant="ghost" className="ml-auto" disabled={busy || disabled}
            onClick={() => void track(dismiss())}>{label("eval_dismiss")}</Button>
        </div>)}
  </div>;
}
