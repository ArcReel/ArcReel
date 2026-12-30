import { useEffect, useEffectEvent, useState } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import type { TtsVoiceOption, VoiceSourceKind } from "@/types";
import { reportNonAbortError, voidCall } from "@/utils/async";

export interface TtsModelCapabilities {
  supportedVoiceSources: VoiceSourceKind[];
  supportsDynamicVoices: boolean;
  supportsDirection: boolean;
  supportsParalinguisticTags: boolean;
  supportsNarrationTts: boolean;
  supportsSpeed: boolean;
  speedBounds: [number, number] | null;
  maxReferenceAudioCount: number;
  referenceTranscriptRequired: boolean;
  closedVoices: boolean;
  refreshVoices: () => void;
  voicesUnavailable: boolean;
  refreshing: boolean;
  voices: TtsVoiceOption[];
}

export function useTtsModelCapabilities(
  backend: string,
  onResolved?: (backend: string, capabilities: TtsModelCapabilities) => void,
): TtsModelCapabilities | null {
  const { i18n } = useTranslation();
  const language = i18n.language;
  const [revision, setRevision] = useState(0);
  const [answer, setAnswer] = useState<{ backend: string; capabilities: TtsModelCapabilities } | null>(null);
  const notify = useEffectEvent((model: string, caps: TtsModelCapabilities) => onResolved?.(model, caps));
  useEffect(() => {
    if (!backend) return;
    const controller = new AbortController();
    voidCall((async () => {
      try {
        const res = await API.getTtsModelCapabilities(backend, { signal: controller.signal });
        if (controller.signal.aborted) return;
        const capabilities: TtsModelCapabilities = {
          supportedVoiceSources: res.supported_voice_sources ?? ["preset"],
          supportsDynamicVoices: res.supports_dynamic_voices ?? false,
          supportsDirection: res.supports_direction ?? false,
          supportsParalinguisticTags: res.supports_paralinguistic_tags ?? false,
          supportsNarrationTts: res.supports_narration_tts ?? true,
          supportsSpeed: res.supports_speed,
          speedBounds: res.speed_bounds ?? null,
          maxReferenceAudioCount: res.max_reference_audio_count ?? 0,
          referenceTranscriptRequired: res.reference_transcript_required ?? false,
          closedVoices: res.closed_voices ?? false,
          voices: res.voices,
          voicesUnavailable: res.voices_unavailable ?? false,
          refreshing: false,
          refreshVoices: () => {
            setAnswer((prev) => prev && { ...prev, capabilities: { ...prev.capabilities, refreshing: true } });
            setRevision((n) => n + 1);
          },
        };
        setAnswer({ backend, capabilities });
        notify(backend, capabilities);
      } catch (err) {
        if (controller.signal.aborted) return;
        setAnswer((prev) => prev?.backend === backend
          ? { backend, capabilities: { ...prev.capabilities, refreshing: false, voicesUnavailable: true } }
          : null);
        reportNonAbortError("tts-capabilities", err, controller.signal);
      }
    })());
    return () => controller.abort();
  }, [backend, language, revision]);
  return answer?.backend === backend ? answer.capabilities : null;
}
