import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ImagePayload, MediaAttachmentRef } from "@/types";
import { uid } from "@/utils/id";
import {
  dataUrlByteLength,
  MAX_ENCODED_IMAGE_BYTES,
  MAX_IMAGE_FILE_BYTES,
  TRANSCODED_IMAGE_MIME_TYPE,
  transcodeImageToJpeg,
  type TranscodeResult,
} from "@/utils/media/image-transcode";

export const MAX_ATTACHED_IMAGES = 5;

const TRANSCODE_FAILURE_HINTS = {
  oversized: "image_still_too_large_hint",
  gif: "image_gif_unsupported_hint",
  decode: "image_unreadable_hint",
} as const;

const HISTORICAL_TRANSCODE_FAILURE_HINTS = {
  oversized: "message_edit_historical_attachment_oversized_hint",
  gif: "message_edit_historical_attachment_gif_hint",
  decode: "message_edit_historical_attachment_unreadable_hint",
} as const;

export interface AttachedImage {
  id: string;
  dataUrl: string;
  mimeType: string;
}

export type ComposerAttachment = AttachedImage | MediaAttachmentRef;

interface PendingAppendTranscode {
  kind: "append";
  file: File;
  generation: number;
}

interface InitialTranscode {
  kind: "initial";
  imageId: string;
  dataUrl: string;
  mimeType: string;
  index: number;
}

interface PendingInitialTranscode extends InitialTranscode {
  generation: number;
}

type PendingTranscode = PendingAppendTranscode | PendingInitialTranscode;

function prepareInitialImages(initialImages: AttachedImage[] | (() => AttachedImage[])) {
  const images = typeof initialImages === "function" ? initialImages() : initialImages;
  const pending: InitialTranscode[] = [];
  images.forEach((image, index) => {
    if (dataUrlByteLength(image.dataUrl) <= MAX_ENCODED_IMAGE_BYTES) return;
    pending.push({
      kind: "initial",
      imageId: image.id,
      dataUrl: image.dataUrl,
      mimeType: image.mimeType,
      index,
    });
  });
  return { images, pending };
}

function dataUrlToFile(pending: PendingInitialTranscode): File {
  const separatorIndex = pending.dataUrl.indexOf(",");
  if (separatorIndex < 0) throw new Error("invalid image data URL");
  const binary = atob(pending.dataUrl.slice(separatorIndex + 1));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return new File([bytes], `historical-attachment-${pending.index + 1}`, { type: pending.mimeType });
}

export function imagePayloadToAttachment(image: ImagePayload): AttachedImage {
  return {
    id: uid(),
    dataUrl: `data:${image.media_type};base64,${image.data}`,
    mimeType: image.media_type,
  };
}

export function attachmentToImagePayload(image: AttachedImage): ImagePayload {
  const separatorIndex = image.dataUrl.indexOf(",");
  return {
    data: separatorIndex >= 0 ? image.dataUrl.slice(separatorIndex + 1) : "",
    media_type: image.mimeType,
  };
}

export function imageFileError(file: File) {
  if (file.type === "image/gif") return "image_gif_unsupported_hint";
  if (file.size > MAX_IMAGE_FILE_BYTES) return "image_too_large_hint";
  if (!file.size) return "image_unreadable_hint";
  return null;
}

// 同一事件内可能连续添加附件，容量判断必须能读到尚未渲染的变更。
export function useAttachmentList<T>(initial: T[]) {
  const [items, setItems] = useState(initial);
  const current = useRef(initial);
  const update = useCallback((change: (items: T[]) => T[]) => {
    current.current = change(current.current);
    setItems(current.current);
  }, []);
  return { items, update, size: () => current.current.length };
}

export function useImageAttachments(
  setError: (message: string | null) => void,
  initialImages: AttachedImage[] | (() => AttachedImage[]) = [],
) {
  const { t } = useTranslation("dashboard");
  const tRef = useRef(t);
  const [initialState] = useState(() => prepareInitialImages(initialImages));
  const { items: images, update: setImages, size } = useAttachmentList(initialState.images);
  const [pendingTranscodes, setPendingTranscodes] = useState(initialState.pending.length);
  const generationRef = useRef(0);
  const pendingSlotsRef = useRef(0);
  const queueRef = useRef<PendingTranscode[]>([]);
  const transcodingRef = useRef(false);
  const processNextRef = useRef<() => void>(() => {});

  useEffect(() => {
    tRef.current = t;
  }, [t]);

  const processNext = useCallback(() => {
    if (transcodingRef.current) return;
    const pending = queueRef.current.shift();
    if (!pending) return;
    transcodingRef.current = true;

    void (async () => {
      let result: TranscodeResult;
      try {
        const file = pending.kind === "append" ? pending.file : dataUrlToFile(pending);
        result = await transcodeImageToJpeg(file);
      } catch {
        result = { failure: "decode" };
      }

      if (generationRef.current === pending.generation) {
        if ("dataUrl" in result) {
          if (pending.kind === "append") {
            setImages((current) => [
              ...current,
              { id: uid(), dataUrl: result.dataUrl, mimeType: TRANSCODED_IMAGE_MIME_TYPE },
            ]);
          } else {
            setImages((current) => current.map((image) => (
              image.id === pending.imageId
                ? { ...image, dataUrl: result.dataUrl, mimeType: TRANSCODED_IMAGE_MIME_TYPE }
                : image
            )));
          }
        } else if (pending.kind === "append") {
          setError(tRef.current(TRANSCODE_FAILURE_HINTS[result.failure], { name: pending.file.name }));
        } else {
          setImages((current) => current.filter((image) => image.id !== pending.imageId));
          setError(tRef.current(HISTORICAL_TRANSCODE_FAILURE_HINTS[result.failure], {
            index: pending.index + 1,
          }));
        }
        if (pending.kind === "append") {
          pendingSlotsRef.current = Math.max(0, pendingSlotsRef.current - 1);
        }
        setPendingTranscodes((current) => Math.max(0, current - 1));
      }
      transcodingRef.current = false;
      processNextRef.current();
    })();
  }, [setImages, setError]);

  useEffect(() => {
    processNextRef.current = processNext;
  }, [processNext]);

  useEffect(() => {
    const generation = generationRef.current;
    if (initialState.pending.length > 0) {
      queueRef.current.push(...initialState.pending.map((pending) => ({ ...pending, generation })));
      processNext();
    }
    return () => {
      generationRef.current += 1;
      queueRef.current = [];
    };
  }, [initialState.pending, processNext]);

  const enqueueImages = useCallback((files: File[]) => {
    if (!files.length) return;
    const generation = generationRef.current;
    pendingSlotsRef.current += files.length;
    setPendingTranscodes((current) => current + files.length);
    queueRef.current.push(...files.map((file) => ({ kind: "append" as const, file, generation })));
    processNext();
  }, [processNext]);

  const removeImages = useCallback((ids: string[]) => {
    const removed = new Set(ids);
    setImages((current) => current.filter((image) => !removed.has(image.id)));
    setError(null);
  }, [setImages, setError]);

  const invalidatePendingTranscodes = useCallback(() => {
    generationRef.current += 1;
    setPendingTranscodes(0);
    pendingSlotsRef.current = 0;
    queueRef.current = [];
  }, []);

  const clearImages = useCallback(() => {
    invalidatePendingTranscodes();
    setImages(() => []);
    setError(null);
  }, [invalidatePendingTranscodes, setImages, setError]);

  return {
    images,
    occupiedSlots: () => size() + pendingSlotsRef.current,
    isReading: pendingTranscodes > 0,
    enqueueImages,
    clearImages,
    removeImage: (id: string) => removeImages([id]),
    removeImages,
    invalidatePendingTranscodes,
  };
}
