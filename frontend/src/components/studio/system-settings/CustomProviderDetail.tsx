import { ProviderDetailFallback } from "./ProviderDetailFallback";
import { useCallback, useEffect, useState } from "react";
import { API } from "@/api";
import type { CustomProviderInfo, ProviderMultiplierInfo, SponsorPreset } from "@/types";
import { errMsg, voidCall } from "@/utils/async";
import { CustomProviderForm } from "./CustomProviderForm";

interface CustomProviderDetailProps {
  providerId: number;
  initialModelId?: string;
  sponsors?: SponsorPreset[];
  autoVerify?: boolean;
  onAutoVerifyConsumed?: () => void;
  onDeleted: () => void;
  onSaved: () => void;
}

export function CustomProviderDetail({
  providerId,
  initialModelId,
  sponsors,
  autoVerify = false,
  onAutoVerifyConsumed,
  onDeleted,
  onSaved,
}: CustomProviderDetailProps) {
  const [provider, setProvider] = useState<CustomProviderInfo | null>(null);
  const [multiplier, setMultiplier] = useState<ProviderMultiplierInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    voidCall(
      Promise.all([
        API.getCustomProvider(providerId, { signal: controller.signal }),
        API.getProviderMultiplier(`custom-${providerId}`, { signal: controller.signal }),
      ])
        .then(([data, multiplierInfo]) => {
          if (controller.signal.aborted) return;
          setProvider(data);
          setMultiplier(multiplierInfo);
        })
        .catch((err: unknown) => {
          if (!controller.signal.aborted) setLoadError(errMsg(err));
        }),
    );
    return () => {
      controller.abort();
    };
  }, [providerId, reloadKey]);

  const handleSaved = useCallback(
    (updated?: CustomProviderInfo) => {
      if (updated) setProvider(updated);
      onSaved();
    },
    [onSaved],
  );

  if (loadError || !provider || !multiplier) {
    return (
      <ProviderDetailFallback
        error={loadError}
        onRetry={() => {
          setLoadError(null);
          setReloadKey((k) => k + 1);
        }}
      />
    );
  }

  return (
    <CustomProviderForm
      existing={provider}
      providerMultiplier={multiplier}
      focusModelId={initialModelId}
      sponsors={sponsors}
      autoVerify={autoVerify}
      onAutoVerifyConsumed={onAutoVerifyConsumed}
      onSaved={handleSaved}
      onDeleted={onDeleted}
    />
  );
}
