import { StageColumns } from "../StudioStageColumns";
import { AssetStage } from "./AssetStage";

export function AssetWorkspace() {
  return <AssetStage>{(stage, inspector) => <StageColumns stage={stage} inspector={inspector} />}</AssetStage>;
}
