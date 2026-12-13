import { AssetSheetBatchNotifications } from "./AssetSheetBatchNotifications";
import { useTaskFailureNotifications } from "@/hooks/useTaskFailureNotifications";

interface TaskFailureListenerProps {
  projectName?: string | null;
  batchesHandled?: boolean;
}

export function TaskFailureListener({ projectName, batchesHandled }: TaskFailureListenerProps) {
  useTaskFailureNotifications(projectName, batchesHandled);
  if (batchesHandled) return null;
  return <AssetSheetBatchNotifications projectName={projectName} />;
}
