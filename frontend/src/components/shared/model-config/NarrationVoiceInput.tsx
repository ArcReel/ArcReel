import { useMemo, useState } from "react";
import { LoaderCircle, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import {
  Combobox,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxItem,
  ComboboxList,
  ComboboxTrigger,
} from "@/components/ui/combobox";
import { Input } from "@/components/ui/input";
import type { TtsVoiceOption } from "@/types";

interface Props {
  id: string;
  value: string;
  onChange: (next: string) => void;
  voices: readonly TtsVoiceOption[];
  closedVoices?: boolean;
  loading?: boolean;
  disabled?: boolean;
  "aria-label"?: string;
  "aria-describedby"?: string;
  "aria-invalid"?: boolean;
}

export function NarrationVoiceInput({
  id,
  value,
  onChange,
  voices,
  closedVoices = false,
  loading = false,
  disabled = false,
  ...aria
}: Props) {
  const { t } = useTranslation("dashboard");
  const [query, setQuery] = useState("");

  const trimmedQuery = query.trim();
  const needle = trimmedQuery.toLowerCase();

  const voiceById = useMemo(() => new Map(voices.map((voice) => [voice.id, voice])), [voices]);
  const matchedVoice = value ? voiceById.get(value) : undefined;

  const filteredIds = useMemo(() => {
    const matched = needle
      ? voices
          .filter((voice) => voice.id.toLowerCase().includes(needle) || voice.label.toLowerCase().includes(needle))
          .map((voice) => voice.id)
      : voices.map((voice) => voice.id);
    if (!closedVoices && trimmedQuery && !voiceById.has(trimmedQuery)) {
      return [...matched, trimmedQuery];
    }
    return matched;
  }, [voices, needle, closedVoices, trimmedQuery, voiceById]);

  const allIds = useMemo(() => {
    const ids = voices.map((voice) => voice.id);
    if (value && !voiceById.has(value)) ids.push(value);
    if (!closedVoices && trimmedQuery && !voiceById.has(trimmedQuery) && trimmedQuery !== value) {
      ids.push(trimmedQuery);
    }
    return ids;
  }, [voices, value, voiceById, closedVoices, trimmedQuery]);

  if (voices.length === 0) {
    return (
      <Input
        id={id}
        value={value}
        disabled={disabled}
        autoComplete="off"
        spellCheck={false}
        placeholder={t(loading ? "voice_sample_voice_loading" : "narration_voice_input_placeholder")}
        onChange={(e) => onChange(e.target.value)}
        {...aria}
      />
    );
  }

  const displayText = matchedVoice
    ? matchedVoice.label
    : value || t(loading ? "voice_sample_voice_loading" : "narration_voice_placeholder");

  return (
    <Combobox<string>
      items={allIds}
      filteredItems={filteredIds}
      value={value || null}
      onValueChange={(next) => {
        if (next !== null) {
          onChange(next);
          setQuery("");
        }
      }}
      inputValue={query}
      onInputValueChange={setQuery}
      disabled={disabled}
      itemToStringLabel={(voiceId) => voiceById.get(voiceId)?.label ?? voiceId}
    >
      <ComboboxTrigger
        id={id}
        disabled={disabled}
        aria-label={aria["aria-label"]}
        aria-describedby={aria["aria-describedby"]}
        aria-invalid={aria["aria-invalid"]}
        render={<Button variant="outline" className="w-full justify-between font-normal" />}
      >
        <span className={cn("flex min-w-0 flex-1 items-center gap-2 truncate text-left", !value && "text-muted-foreground")}>
          {loading && <LoaderCircle aria-hidden className="size-3.5 shrink-0 animate-spin text-muted-foreground" />}
          <span className="truncate">{displayText}</span>
        </span>
      </ComboboxTrigger>
      <ComboboxContent aria-label={t("narration_voice_label")}>
        <ComboboxInput
          showTrigger={false}
          placeholder={t("narration_voice_search_placeholder")}
          aria-label={t("narration_voice_search_placeholder")}
          autoComplete="off"
          spellCheck={false}
        />
        <ComboboxEmpty>{t("narration_voice_empty")}</ComboboxEmpty>
        <ComboboxList>
          {(voiceId: string) => {
            const voice = voiceById.get(voiceId);
            if (!voice) {
              return (
                <ComboboxItem key={voiceId} value={voiceId}>
                  <Plus aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate">{t("narration_voice_use_custom", { id: voiceId })}</span>
                </ComboboxItem>
              );
            }
            return (
              <ComboboxItem key={voice.id} value={voice.id} className="items-start">
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className="truncate">{voice.label}</span>
                  {voice.label !== voice.id && (
                    <span className="truncate font-mono text-xs text-muted-foreground">{voice.id}</span>
                  )}
                </span>
              </ComboboxItem>
            );
          }}
        </ComboboxList>
      </ComboboxContent>
    </Combobox>
  );
}
