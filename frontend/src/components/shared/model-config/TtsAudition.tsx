import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LoaderCircle, Play, RefreshCw, Square } from "lucide-react";
import { API, ApiRequestError } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { TtsModelCapabilities } from "@/hooks/useTtsModelCapabilities";
import type { TtsAuditionRequest } from "@/types";

interface Props {
  backend: string;
  voice: string;
  speed?: number | null;
  direction?: string | null;
  capabilities: TtsModelCapabilities | null;
  readOnly?: boolean;
}

export function VoiceRefreshButton({
  capabilities,
  disabled,
}: {
  capabilities: TtsModelCapabilities | null;
  disabled?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  if (!capabilities?.supportsDynamicVoices) return null;
  return (
    <Button
      type="button"
      variant="outline"
      size="icon"
      aria-label={t("tts_refresh_voices")}
      title={t("tts_refresh_voices")}
      disabled={disabled || capabilities.refreshing}
      onClick={capabilities.refreshVoices}
    >
      <RefreshCw className={capabilities.refreshing ? "animate-spin" : undefined} />
    </Button>
  );
}

export function TtsVoicesStatus({ capabilities }: { capabilities: TtsModelCapabilities | null }) {
  const { t } = useTranslation("dashboard");
  if (!capabilities?.voicesUnavailable) return null;
  if (capabilities.voices.length > 0) {
    return <p className="text-xs text-muted-foreground">{t("tts_voices_fallback")}</p>;
  }
  return (
    <p role="alert" className="text-xs text-warn">
      {t("tts_voices_failed")}
    </p>
  );
}

export function TtsAudition({ backend, voice, speed, direction, capabilities }: Props) {
  const { t, i18n } = useTranslation("dashboard");
  const slash = backend.indexOf("/");
  const draft: TtsAuditionRequest = {
    provider: backend.slice(0, slash),
    model: backend.slice(slash + 1),
    voice: voice.trim() || undefined,
    speed: capabilities?.supportsSpeed === false ? undefined : speed ?? undefined,
    direction: capabilities?.supportsDirection === false ? undefined : direction?.trim() || undefined,
    language_type: i18n.language.startsWith("en") ? "English" : "Chinese",
  };
  const disabled =
    slash < 1 ||
    !draft.model ||
    capabilities?.supportsNarrationTts === false ||
    (!draft.voice && !capabilities?.supportedVoiceSources.includes("prompt_only"));
  return (
    <div className="flex flex-col gap-1.5 border-t border-border/60 pt-3">
      <div className="flex flex-wrap items-center gap-2.5">
        <AuditionPlayer key={JSON.stringify(draft)} draft={draft} disabled={disabled} />
        <span className="text-xs text-muted-foreground">{t("tts_audition_hint")}</span>
      </div>
    </div>
  );
}

function AuditionPlayer({ draft, disabled }: { draft: TtsAuditionRequest; disabled: boolean }) {
  const { t } = useTranslation("dashboard");
  const [state, setState] = useState<"idle" | "loading" | "playing">("idle");
  const [error, setError] = useState("");
  const release = useRef<(() => void) | null>(null);
  useEffect(() => () => release.current?.(), []);

  function stop() {
    release.current?.();
    release.current = null;
    setState("idle");
  }

  async function play() {
    if (release.current) return;
    const controller = new AbortController();
    release.current = () => controller.abort();
    setError("");
    setState("loading");
    try {
      const blob = await API.auditionTts(draft, controller.signal);
      if (controller.signal.aborted) return;
      const audio = new Audio();
      const url = URL.createObjectURL(blob);
      release.current = () => {
        controller.abort();
        audio.onended = audio.onerror = null;
        audio.pause();
        URL.revokeObjectURL(url);
      };
      audio.onended = stop;
      audio.onerror = () => {
        stop();
        setError(t("tts_audition_failed"));
      };
      audio.src = url;
      await audio.play();
      if (!controller.signal.aborted) setState("playing");
    } catch (err) {
      if (controller.signal.aborted) return;
      stop();
      setError(err instanceof ApiRequestError ? err.message : t("tts_audition_failed"));
    }
  }

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={disabled || state === "loading"}
        onClick={state === "playing" ? stop : () => void play()}
      >
        {state === "playing" ? (
          <>
            <Square />
            {t("tts_audition_stop")}
          </>
        ) : state === "loading" ? (
          <>
            <LoaderCircle className="animate-spin" />
            {t("tts_audition_loading")}
          </>
        ) : (
          <>
            <Play />
            {t("tts_audition")}
          </>
        )}
      </Button>
      {error && (
        <p role="alert" className="basis-full text-xs text-destructive">
          {error}
        </p>
      )}
    </>
  );
}

export function NarrationDirection({ value, onChange }: { value?: string | null; onChange: (value: string) => void }) {
  const { t } = useTranslation("dashboard");
  return (
    <label className="flex flex-col gap-1.5 text-xs font-medium text-muted-foreground">
      {t("tts_direction")}
      <Input
        value={value ?? ""}
        maxLength={1000}
        placeholder={t("tts_direction_hint")}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}
