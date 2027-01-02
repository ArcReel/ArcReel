import type {
  FreeGenerationEstimateRequest,
  FreeGenerationEstimateResponse,
  FreeGenerationRequest,
  FreeGenerationResponse,
  LibraryItem,
  MaterialImpact,
  MaterialRecord,
  MaterialTarget,
  ProjectSourceItem,
} from "@/types/materials";
import { openSseStream } from "@/utils/sse-stream";
import { API_BASE, apiTransport, sseHeaders, sseErrorHandler, withAuth, throwIfNotOk } from "./transport";

type Project = string | undefined;
type Page<T> = { items: T[]; total: number; limit: number; offset: number };
const root = (project: Project) =>
  project ? `/projects/${encodeURIComponent(project)}/materials` : "/materials/global";
const post = <T>(path: string, body: unknown) =>
  apiTransport.request<T>(path, { method: "POST", body: JSON.stringify(body) });
const endFrame = (project: string, id: string) =>
  `/projects/${encodeURIComponent(project)}/shots/${encodeURIComponent(id)}/end-frame`;

export function materialUrl(project: Project, item: LibraryItem, width?: number) {
  const global = "scope" in item && item.scope === "global";
  const path = item.relative_path.split("/").map(encodeURIComponent);
  const base = global
    ? "global-materials/" + path.slice(1).join("/")
    : "files/" + encodeURIComponent(project ?? "") + "/" + path.join("/");
  const query = new URLSearchParams();
  if (width && item.media_type === "image") query.set("w", String(width));
  if ("content_version_id" in item) query.set("v", item.content_version_id);
  return API_BASE + "/" + base + (query.size ? "?" + query.toString() : "");
}

export const materialsApi = {
  list: (project: Project, params: URLSearchParams, signal: AbortSignal) =>
    apiTransport.request<Page<MaterialRecord>>(root(project) + "?" + params.toString(), { signal }),
  sources: (project: string, params: URLSearchParams, signal: AbortSignal) =>
    apiTransport.request<Page<ProjectSourceItem>>(root(project) + "/sources?" + params.toString(), { signal }),
  upload(project: Project, file: File) {
    const body = new FormData();
    body.append("file", file);
    return apiTransport.request<MaterialRecord>(root(project) + "/upload", { method: "POST", headers: {}, body });
  },
  async file(project: Project, item: LibraryItem) {
    const response = await fetch(materialUrl(project, item), withAuth());
    await throwIfNotOk(response, response.statusText);
    const blob = await response.blob();
    return new File([blob], item.relative_path.split("/").at(-1)!, { type: blob.type });
  },
  patch: (project: Project, id: string, changes: Partial<Pick<MaterialRecord, "name" | "favorite">>) =>
    apiTransport.request<MaterialRecord>(root(project) + "/" + id, { method: "PATCH", body: JSON.stringify(changes) }),
  remove: (project: Project, id: string) => apiTransport.request(root(project) + "/" + id, { method: "DELETE" }),
  batchDelete: (project: Project, ids: string[]) => post(root(project) + "/batch-delete", { material_ids: ids }),
  impact: (project: string, id: string) => apiTransport.request<MaterialImpact>(root(project) + "/" + id + "/impact"),
  saveToGlobal: (project: string, source: Pick<ProjectSourceItem, "resource_type" | "resource_id"> & {
    version?: number | null; name?: string; operation_id: string;
  }) => post<MaterialRecord>(root(project) + "/save-to-global", source),
  saveFromTarget: (project: string, { resource_type, resource_id, version }: Pick<ProjectSourceItem, "resource_type" | "resource_id" | "version">) =>
    post<MaterialRecord>(root(project) + "/save-from-target", { resource_type, resource_id, version }),
  adopt: (project: string, id: string) => post<MaterialRecord>(root(project) + "/adopt-global", { material_id: id }),
  promote: (project: string, id: string) => post<MaterialRecord>(root(project) + "/" + id + "/promote-global", {}),
  apply: (project: string, id: string, target: MaterialTarget) => post(root(project) + "/" + id + "/apply", target),
  selectEnd: (project: string, id: string, script_file: string, source_path: string) =>
    post(endFrame(project, id) + "/select", { script_file, source_path }),
  clearEnd: (project: string, id: string, file: string) =>
    apiTransport.request(endFrame(project, id) + "?script_file=" + encodeURIComponent(file), { method: "DELETE" }),
  estimate: (project: Project, body: FreeGenerationEstimateRequest) =>
    post<FreeGenerationEstimateResponse>(root(project) + "/generate/estimate", body),
  generate: (project: Project, body: FreeGenerationRequest) =>
    post<FreeGenerationResponse>(root(project) + "/generate", body),
  subscribe(refresh: () => void) {
    let seenReady = false;
    return openSseStream({
      url: API_BASE + "/events/stream",
      headers: sseHeaders,
      onError: sseErrorHandler(),
      onMessage({ event }) {
        if (event === "ready") {
          // 首次建连时调用方已经发起首屏拉取，跳过重复刷新；断线重连后的 ready 仍触发刷新以补齐断连窗口。
          if (seenReady) refresh();
          seenReady = true;
          return;
        }
        if (event === "change") refresh();
      },
    });
  },
};
