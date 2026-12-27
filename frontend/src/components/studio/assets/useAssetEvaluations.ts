import { useEffect, useState } from "react";
import { assetEvaluations } from "@/api/versions";
import { useProjectsStore } from "@/stores/projects-store";
import type { EvaluationFlag } from "@/types/media-evaluation";

type Flags = Record<string, EvaluationFlag[]>;
const requests = new Map<string, { controller: AbortController; promise: Promise<Flags>; users: number }>();

export function useAssetEvaluations(project: string) {
  const revision = useProjectsStore(s => s.projectSnapshotRevisions[project]);
  const key = JSON.stringify([project, revision]);
  const [result, setResult] = useState<{ key: string; flags: Flags }>();
  useEffect(() => {
    let request = requests.get(key);
    if (!request) {
      const controller = new AbortController();
      request = { controller, promise: assetEvaluations(project, controller.signal), users: 0 };
      requests.set(key, request);
    }
    request.users++;
    let active = true;
    void request.promise.then(flags => {
      if (active) setResult({ key, flags });
    }).catch(() => {
      if (active) setResult(undefined);
    });
    return () => {
      active = false;
      if (--request.users === 0) {
        request.controller.abort();
        requests.delete(key);
      }
    };
  }, [key, project]);
  return result?.key === key ? result.flags : undefined;
}
