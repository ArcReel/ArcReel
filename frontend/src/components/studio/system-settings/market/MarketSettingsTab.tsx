import { FileRowsSkeleton } from "../../shared/StudioSkeleton";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { SettingsFooter } from "@/components/studio/system-settings/SettingsBody";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { MarketSourceInfo } from "@/types";
import { errMsg } from "@/utils/async";
import { MarketSourceList } from "./MarketSourceList";

export function MarketSettingsTab({
  active,
  focusProxyRef,
  sources,
  onSourcesChange,
  refreshingIds,
  refreshingAll,
  onRefresh,
  onRefreshAll,
}: {
  active: boolean;
  focusProxyRef: RefObject<boolean>;
  sources: MarketSourceInfo[];
  onSourcesChange: (update: (current: MarketSourceInfo[]) => MarketSourceInfo[]) => void;
  refreshingIds: ReadonlySet<number>;
  refreshingAll: boolean;
  onRefresh: (id: number) => void;
  onRefreshAll: () => void;
}) {
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-6">
      <MarketSourceList
        sources={sources}
        onSourcesChange={onSourcesChange}
        refreshingIds={refreshingIds}
        refreshingAll={refreshingAll}
        onRefresh={onRefresh}
        onRefreshAll={onRefreshAll}
      />
      <GithubProxySettings active={active} focusProxyRef={focusProxyRef} />
    </div>
  );
}

function LoadErrorRow({ message, onRetry }: { message: string; onRetry: () => void }) {
  const { t } = useTranslation("common");
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm text-destructive" role="alert">
      {message}
      <Button variant="outline" size="sm" onClick={onRetry}>
        {t("retry")}
      </Button>
    </div>
  );
}

interface ProxyFields {
  market_github_proxy_prefix: string;
}

function GithubProxySettings({ active, focusProxyRef }: { active: boolean; focusProxyRef: RefObject<boolean> }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const titleId = useId();
  const inputId = useId();
  const hintId = useId();
  const [saved, setSaved] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const loadController = useRef<AbortController | null>(null);
  const load = useCallback(async () => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    setLoadError(null);
    try {
      const { settings } = await API.getSystemConfig({ signal: controller.signal });
      if (controller.signal.aborted) return;
      setSaved(settings.market_github_proxy_prefix ?? "");
    } catch (err) {
      if (controller.signal.aborted) return;
      setLoadError(errMsg(err));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 后异步拉取配置，回调内回写状态
    void load();
    return () => loadController.current?.abort();
  }, [load]);

  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    // 设置页保持挂载，等切换到可见页且配置已加载后再聚焦。
    if (active && focusProxyRef.current && input.current) {
      input.current.focus();
      focusProxyRef.current = false;
    }
  }, [active, focusProxyRef, saved]);

  const source = useMemo<ProxyFields>(() => ({ market_github_proxy_prefix: saved ?? "" }), [saved]);
  const save = useCallback(async (value: ProxyFields) => {
    const { settings } = await API.updateSystemConfig({ market_github_proxy_prefix: value.market_github_proxy_prefix });
    const next = settings.market_github_proxy_prefix ?? "";
    setSaved(next);
    return { market_github_proxy_prefix: next };
  }, []);
  const unit = useEditUnit({ source, save });

  return (
    <section aria-labelledby={titleId} className="flex flex-col gap-4 surface-raised ring-1 ring-border/60 p-4">
      <h3 id={titleId} className="text-sm font-medium">
        {t("market_proxy_label")}
      </h3>
      {loadError ? (
        <LoadErrorRow message={loadError} onRetry={() => void load()} />
      ) : saved === null ? (
        <FileRowsSkeleton />
      ) : (
        <>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={inputId}>{t("market_proxy_field_label")}</Label>
            <Input
              ref={input}
              id={inputId}
              type="url"
              aria-describedby={hintId}
              placeholder="https://proxy.example.com/"
              value={unit.value.market_github_proxy_prefix}
              onChange={(event) => unit.setValue({ market_github_proxy_prefix: event.target.value })}
            />
            <p id={hintId} className="text-sm text-muted-foreground">
              {t("market_proxy_hint")}
            </p>
          </div>
          {active && (unit.dirty || unit.status === "saving" || unit.status === "error") && (
            <SettingsFooter constrained>
              <SaveBar unit={unit} />
            </SettingsFooter>
          )}
        </>
      )}
    </section>
  );
}
