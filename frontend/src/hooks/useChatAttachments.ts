import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiRequestError } from "@/api/errors";
import { agentApi } from "@/api/agent";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { MediaAttachment } from "@/types";
import { uid } from "@/utils/id";
import { imageFileError, MAX_ATTACHED_IMAGES, useAttachmentList, useImageAttachments, type AttachedImage } from "./useImageAttachments";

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

interface AttachmentOptions {
  draftKey?: string;
  initialImages?: AttachedImage[] | (() => AttachedImage[]);
  initialMedia?: MediaAttachment[];
}

export function useChatAttachments({ draftKey, initialImages, initialMedia = [] }: AttachmentOptions = {}) {
  const { t } = useTranslation("dashboard");
  const [error, setError] = useState<string | null>(null);
  const imageState = useImageAttachments(setError, initialImages);
  const { clearImages } = imageState;
  const { items: files, update: setFiles, size: mediaCount } = useAttachmentList<MediaAttachment | MediaUpload>(initialMedia);
  const controllers = useRef(new Map<string, AbortController>());
  const [owner, setOwner] = useState(draftKey);

  useEffect(() => {
    const active = controllers.current;
    return () => {
      for (const controller of active.values()) controller.abort();
      active.clear();
      if (draftKey !== undefined) {
        setFiles(() => []);
        clearImages();
      }
    };
  }, [draftKey, clearImages, setFiles]);

  const removeMedia = useCallback((id: string) => {
    controllers.current.get(id)?.abort();
    controllers.current.delete(id);
    setFiles(items => items.filter(item => ("id" in item ? item.id : item.attachment_id) !== id));
    setError(null);
  }, [setFiles]);

  const addFiles = (files: File[]) => {
    setOwner(draftKey);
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
    const capacity = Math.max(0, MAX_ATTACHED_IMAGES - imageState.occupiedSlots() - mediaCount());
    if (valid.length > capacity) setError(t("max_attachments_hint", { count: MAX_ATTACHED_IMAGES }));
    const selected = valid.slice(0, capacity);
    imageState.enqueueImages(selected.filter(file => file.type.startsWith("image/")));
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
        (err: unknown) => {
          if (controller.signal.aborted) return;
          removeMedia(id);
          setError(err instanceof ApiRequestError
            ? `${file.name} — ${err.message}`
            : t("chat_upload_failed", { name: file.name }));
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

  const current = owner === draftKey;
  const images = current ? imageState.images : [];
  const media = current ? files.filter(item => "attachment_id" in item) : [];
  const uploads = current ? files.filter(item => "percent" in item) : [];
  return {
    images, media, uploads, addFiles, handlePaste, removeMedia,
    removeImage: imageState.removeImage,
    removeImages: imageState.removeImages,
    invalidatePendingTranscodes: imageState.invalidatePendingTranscodes,
    count: images.length + media.length + uploads.length,
    isReading: current && (imageState.isReading || uploads.length > 0),
    error: current ? error : null,
  };
}
