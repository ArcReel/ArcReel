import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { agentApi } from "@/api/agent";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { MediaAttachment } from "@/types";
import { uid } from "@/utils/id";
import { imageFileError, MAX_ATTACHED_IMAGES, useImageAttachments, type AttachedImage } from "./useImageAttachments";

const MEDIA_EXTENSIONS: Record<string, string[]> = {
  "audio/mpeg": ["mp3"],
  "audio/mp4": ["mp4", "m4a"],
  "audio/x-m4a": ["m4a"],
  "audio/aac": ["aac"],
  "audio/wav": ["wav"],
  "audio/x-wav": ["wav"],
  "audio/flac": ["flac"],
  "audio/ogg": ["ogg", "oga", "opus"],
  "audio/webm": ["webm"],
  "video/mp4": ["mp4", "m4v"],
  "video/webm": ["webm"],
  "video/quicktime": ["mov"],
  "video/x-matroska": ["mkv"],
  "video/ogg": ["ogv", "ogg"],
};

export const CHAT_FILE_TYPES = "image/*,audio/*,video/*";
export const isChatFile = (file: { type: string }) => /^(image|audio|video)\//.test(file.type);

export type MediaUpload = { id: string; name: string; percent: number };

export function useChatAttachments(initialImages?: () => AttachedImage[], initialMedia: MediaAttachment[] = []) {
  const imageState = useImageAttachments(initialImages);
  const { t } = useTranslation("dashboard");
  const [files, setFiles] = useState<(MediaAttachment | MediaUpload)[]>(initialMedia);
  const media = files.filter(item => "attachment_id" in item);
  const uploads = files.filter(item => "percent" in item);
  const [error, setError] = useState<string | null>(null);
  const controllers = useRef(new Map<string, AbortController>());
  const count = imageState.images.length + files.length;

  const cancelUploads = useCallback(() => {
    for (const controller of controllers.current.values()) controller.abort();
    controllers.current.clear();
  }, []);
  useEffect(() => cancelUploads, [cancelUploads]);

  const clearMedia = useCallback(() => {
    cancelUploads();
    setFiles([]);
    setError(null);
  }, [cancelUploads]);

  const removeMedia = useCallback((id: string) => {
    controllers.current.get(id)?.abort();
    controllers.current.delete(id);
    setFiles(items => items.filter(item => ("id" in item ? item.id : item.attachment_id) !== id));
  }, []);

  const addFiles = (files: File[]) => {
    const project = useProjectsStore.getState().currentProjectName;
    setError(null);
    const valid = files.filter(file => {
      if (!isChatFile(file)) return false;
      if (file.type.startsWith("image/")) {
        const hint = imageFileError(file);
        if (!hint) return true;
        setError(t(hint, { name: file.name }));
      } else {
        const name = file.name.toLowerCase();
        const supported = MEDIA_EXTENSIONS[file.type]?.some(ext => name.endsWith(`.${ext}`));
        if (project && supported && file.size > 0 && file.size <= 50 * 1024 * 1024) return true;
        setError(t("chat_upload_failed", { name: file.name }));
      }
      return false;
    });
    const capacity = Math.max(0, MAX_ATTACHED_IMAGES - count);
    if (valid.length > capacity) setError(t("max_attachments_hint", { count: MAX_ATTACHED_IMAGES }));
    const selected = valid.slice(0, capacity);
    imageState.addFiles(selected.filter(file => file.type.startsWith("image/")));
    if (!project) return;
    const session = useAssistantStore.getState().currentSessionId;
    for (const file of selected) {
      if (file.type.startsWith("image/")) continue;
      const id = uid();
      const controller = new AbortController();
      controllers.current.set(id, controller);
      setFiles(items => [...items, { id, name: file.name, percent: 0 }]);
      const progress = (percent: number) => {
        setFiles(items => items.map(item => "id" in item && item.id === id ? { ...item, percent } : item));
      };
      void agentApi.uploadAssistantMedia(project, session, file, controller.signal, progress).then(
        uploaded => {
          if (!controllers.current.delete(id)) return;
          setFiles(items => items.map(item => "id" in item && item.id === id ? uploaded : item));
        },
        () => {
          if (controller.signal.aborted) return;
          removeMedia(id);
          setError(t("chat_upload_failed", { name: file.name }));
        },
      );
    }
  };

  const handlePaste = (event: React.ClipboardEvent) => {
    const files = Array.from(event.clipboardData.items)
      .filter(isChatFile)
      .map((item) => item.getAsFile())
      .filter((file): file is File => file !== null);
    if (files.length === 0) return;
    event.preventDefault();
    addFiles(files);
  };

  return {
    ...imageState, media, uploads, addFiles, handlePaste, clearMedia, removeMedia, count,
    isReading: imageState.isReading || uploads.length > 0,
    error: error ?? imageState.error,
  };
}
