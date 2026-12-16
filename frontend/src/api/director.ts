import type { DirectorScene } from "@/types/director";
import i18n from "@/i18n";
import { API_BASE, apiTransport, throwIfNotOk, withAuth } from "./transport";

export interface DirectorShot {
  projectName: string;
  episode: number;
  resourceId: string;
}

export interface CompositionRef {
  schema_version: 1;
  scene_digest: string;
  image_digest: string;
  camera_id: string;
  aspect_ratio: string;
  mapping: { object_id: string; proxy: string; name: string }[];
}

export interface DirectorState {
  enabled?: boolean;
  aspect_ratio: string;
  binding_token: string;
  revision: number;
  scene: DirectorScene | null;
  scene_digest: string | null;
  assets: string[];
  invalid_assets: string[];
  applied: CompositionRef | null;
  script_fingerprint: string;
}

export interface DirectorPreview {
  reference_count: number;
  warnings: string[];
  mapping?: CompositionRef["mapping"];
  max_reference_images?: number | null;
  model?: string;
  affected?: string[];
}

interface Version {
  binding_token: string;
  expected_revision: number;
}

interface ApplyFields extends Version {
  expected_script_fingerprint: string;
  scene_digest: string;
  camera_id: string;
}

function endpoint({ projectName, episode, resourceId }: DirectorShot) {
  return `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/shots/${encodeURIComponent(resourceId)}/director`;
}

export const directorApi = {
  getScene(shot: DirectorShot, signal?: AbortSignal) {
    return apiTransport.request<DirectorState>(endpoint(shot), { signal });
  },
  getApplied(shot: DirectorShot, signal?: AbortSignal) {
    return apiTransport.request<{ scene: DirectorScene; image_url: string } | null>(
      `${endpoint(shot)}/applied`, { signal },
    );
  },
  async getAppliedImage(url: string, signal?: AbortSignal) {
    // Applied images are authenticated API resources, not public media URLs.
    if (!url.startsWith(`${API_BASE}/`)) throw new Error(i18n.t("common:load_failed"));
    const response = await fetch(url, withAuth(url.slice(API_BASE.length), { signal, mode: "same-origin" }));
    await throwIfNotOk(response, i18n.t("common:load_failed"));
    return response.blob();
  },
  saveDraft(shot: DirectorShot, draft: Version & { scene: DirectorScene }) {
    return apiTransport.request<DirectorState>(`${endpoint(shot)}/draft`, {
      method: "PUT", body: JSON.stringify(draft),
    });
  },
  preview(shot: DirectorShot, request: Version & { camera_id: string }) {
    return apiTransport.request<DirectorPreview>(`${endpoint(shot)}/preview`, {
      method: "POST", body: JSON.stringify(request),
    });
  },
  apply(shot: DirectorShot, fields: ApplyFields, image: Blob) {
    const body = new FormData();
    for (const [key, value] of Object.entries(fields)) body.set(key, String(value));
    body.set("image", image, "composition.png");
    // Override transport's JSON default; the browser supplies the multipart boundary.
    return apiTransport.request<DirectorState>(`${endpoint(shot)}/apply`, { method: "POST", headers: {}, body });
  },
  remove(shot: DirectorShot, fingerprint: string) {
    return apiTransport.request<DirectorState>(`${endpoint(shot)}/applied`, {
      method: "DELETE", headers: { "If-Match": fingerprint },
    });
  },
};
