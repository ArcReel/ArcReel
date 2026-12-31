import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Input } from "@/components/ui/input";
import type { CustomProviderInfo, EndpointInputSource, EndpointTestAssets, EndpointTestCredentials, TrialRunInfo } from "@/types";
import { TestField, TestSelect } from "./endpoint-test-primitives";

export function useTrialAssets(inputs: { source: EndpointInputSource }[]) {
  const [assets, setAssets] = useState<EndpointTestAssets>({});
  // 文件控件卸载后，重新添加同一来源也必须重新选文件。
  const entries = Object.entries(assets);
  const active = entries.filter(([key]) => inputs.some(({ source }) => source === key));
  if (active.length !== entries.length) setAssets(Object.fromEntries(active));

  function selectFiles(source: EndpointInputSource, files: FileList | null) {
    const selected = Array.from(files ?? []);
    setAssets((current) => {
      const next = { ...current };
      if (selected.length) next[source] = selected;
      else delete next[source];
      return next;
    });
  }

  return { assets, selectFiles };
}

export function useTrialCredentials(providers: CustomProviderInfo[], placeholder: string, initialBaseUrl = "") {
  const { t } = useTranslation("dashboard");
  const baseUrlId = useId();
  const apiKeyId = useId();
  const [source, setSource] = useState(providers.length ? "provider" : "inline");
  const [providerId, setProviderId] = useState(() => (providers[0] ? String(providers[0].id) : ""));
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl);
  const [apiKey, setApiKey] = useState("");

  const credentials: EndpointTestCredentials = source === "provider"
    ? { provider_id: `custom-${providerId}` }
    : { base_url: baseUrl, api_key: apiKey };

  const fields = (
    <>
      <TestSelect
        label={t("ce_trial_credentials")}
        value={source}
        onValueChange={setSource}
        items={[
          { value: "provider", label: t("ce_trial_creds_provider"), disabled: providers.length === 0 },
          { value: "inline", label: t("ce_trial_creds_inline") },
        ]}
      />
      {source === "provider" ? (
        <TestSelect
          label={t("ce_trial_provider")}
          value={providerId}
          onValueChange={setProviderId}
          items={providers.map((p) => ({ value: String(p.id), label: p.display_name }))}
        />
      ) : (
        <>
          <TestField label={t("base_url")} htmlFor={baseUrlId}>
            <Input
              id={baseUrlId}
              type="url"
              autoComplete="off"
              spellCheck={false}
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder={placeholder}
            />
          </TestField>
          <TestField label={t("credential_secret_label")} htmlFor={apiKeyId}>
            <Input
              mono
              id={apiKeyId}
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={t("ce_trial_key_placeholder")}
            />
          </TestField>
        </>
      )}
    </>
  );
  return { credentials, fields };
}

export function TrialArtifact({ url, mediaType }: { url: string; mediaType: TrialRunInfo["media_type"] }) {
  const { t } = useTranslation("dashboard");
  return mediaType === "image" ? (
    <img
      src={url}
      alt={t("ce_trial_artifact")}
      className="w-full rounded-lg border border-border bg-black object-contain"
    />
  ) : (
    // eslint-disable-next-line jsx-a11y/media-has-caption -- 试生成产物没有可用的字幕源
    <video
      controls
      preload="metadata"
      src={url}
      aria-label={t("ce_trial_artifact")}
      className="w-full rounded-lg border border-border bg-black"
    />
  );
}
