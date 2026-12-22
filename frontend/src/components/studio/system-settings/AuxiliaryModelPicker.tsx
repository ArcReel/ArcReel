import { useRef, useState } from "react";
import { Bot, Check, ChevronDown, Search, Settings, Sparkles } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Link } from "wouter";
import { settingsSectionPath } from "@/app-routes";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { Button } from "@/components/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type { SystemConfigOptions } from "@/types/system/system";
import type { CatalogDisplayNames } from "@/utils/providers/provider-models";

type Choice = NonNullable<SystemConfigOptions["auxiliary_text_models"]>[number];
type Props = CatalogDisplayNames & {
  choices: Choice[];
  value: string;
  onChange: (value: string) => void;
};

function candidate(choice: Choice, names: CatalogDisplayNames, defaultModel: string) {
  const parts = choice.label.split(" · ");
  if (choice.kind === "http") {
    const { provider_id, model_id } = choice;
    const label = names.modelNames[`${provider_id}/${model_id}`] || parts.slice(1).join(" · ") || choice.label;
    return { choice, label, id: model_id, source: provider_id, sourceLabel: names.providerNames[provider_id] || provider_id };
  }
  if (parts[0] === "Agent" && parts.length > 1) parts.shift();
  const label = choice.model ? (parts.length > 1 ? parts.pop()! : choice.model) : defaultModel;
  return { choice, label, id: choice.model, source: `agent:${choice.agent_id}`, sourceLabel: parts.join(" · ") };
}

function SourceIcon({ source }: { source: string }) {
  if (!source) return <Sparkles className="size-4 shrink-0 text-primary" />;
  return source.startsWith("agent:")
    ? <Bot className="size-3.5 shrink-0 text-muted-foreground" />
    : <ProviderIcon providerId={source} className="size-4 shrink-0" />;
}

function Capabilities({ choice }: { choice: Choice }) {
  const { t } = useTranslation("dashboard");
  const pill = "shrink-0 rounded-md bg-muted px-1.5 py-0.5 text-[11px] font-normal text-muted-foreground";
  return <>
    {choice.is_lightweight && <span className={pill}>{t("auxiliary_lightweight")}</span>}
    {choice.supports_vision && <span className={pill}>{t("auxiliary_vision")}</span>}
  </>;
}

export function AuxiliaryModelPicker(props: Props) {
  const { choices, value, onChange } = props;
  const { t } = useTranslation("dashboard");
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [source, setSource] = useState("");
  const [query, setQuery] = useState("");
  const items = choices.map(choice => candidate(choice, props, t("agent_switch_model_cli_default")));
  const sources = new Map([["", t("all")]]);
  for (const item of items) sources.set(item.source, item.sourceLabel);
  const auto = !value || value === "auto";
  const selected = items.find(item => item.choice.value === value);
  const resolved = auto ? items[0] : selected;
  const target = resolved ? `${resolved.sourceLabel} · ${resolved.label}` : value;
  const autoHint = resolved ? t("auxiliary_current", { target }) : t("auto_select_unavailable");
  const needle = query.trim().toLocaleLowerCase();
  const listed = items.filter(item => needle
    ? [item.sourceLabel, item.label, item.id].some(text => text?.toLocaleLowerCase().includes(needle))
    : !source || item.source === source);
  const showAuto = needle ? t("auxiliary_text_auto").toLocaleLowerCase().includes(needle) : !source;
  const first = items[0];
  const row = "flex w-full items-center gap-1.5 rounded-lg px-2 py-2 text-left text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-primary/8";

  function choose(next: string) {
    onChange(next);
    setOpen(false);
    requestAnimationFrame(() => triggerRef.current?.scrollIntoView?.({ block: "nearest" }));
  }

  return <Popover open={open} onOpenChange={next => {
    if (next) {
      setQuery("");
      setSource(selected?.source ?? "");
    }
    setOpen(next);
  }}>
    <PopoverTrigger ref={triggerRef} render={<Button variant="outline" className="w-full justify-between" />}
      data-testid="auxiliary-model-picker-trigger">
      <SourceIcon source={auto ? "" : selected?.source ?? value.split("/")[0].replace(/^http:/, "")} />
      <span className="min-w-0 flex-1 truncate text-left" title={auto ? autoHint : target}>
        {auto ? <>{t("auxiliary_text_auto")} <span className="font-normal text-muted-foreground">· {autoHint}</span></> : target}
      </span>
      {resolved ? <Capabilities choice={resolved.choice} /> : !auto && <span className="text-xs text-muted-foreground">{t("auxiliary_unavailable")}</span>}
      <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
    </PopoverTrigger>
    <PopoverContent align="start" data-testid="auxiliary-model-picker" aria-label={t("auxiliary_text_model")}
      className="sg-agent-picker w-[min(32rem,var(--available-width))] gap-0 overflow-hidden rounded-2xl p-0">
      <div className={cn("flex max-h-(--available-height) divide-x divide-border/70", items.length ? "h-80" : "h-44")}>
        <div className="flex w-[10rem] max-w-[40%] shrink-0 flex-col">
          <div role="tablist" aria-label={t("agent_picker_sources")} aria-orientation="vertical"
            className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto overscroll-contain p-1.5">
            {Array.from(sources, ([key, label]) => (
              <button type="button" key={key} role="tab" aria-selected={key === (needle ? "" : source)}
                className="flex shrink-0 items-center gap-2 rounded-lg px-2 py-2 text-left text-xs hover:bg-muted aria-selected:bg-primary/12 aria-selected:font-medium"
                onClick={() => { setQuery(""); setSource(key); }}>
                <SourceIcon source={key} /><span className="truncate">{label}</span>
              </button>
            ))}
          </div>
          <div className="shrink-0 border-t border-border/60 p-1.5">
            {(["providers", "arcreel-agent"] as const).map(section => (
              <Link key={section} href={settingsSectionPath(section)} onClick={() => setOpen(false)}
                className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-xs text-muted-foreground hover:text-foreground">
                <Settings className="size-3.5 shrink-0" />
                {t(section === "providers" ? "settings_nav_providers" : "settings_arcreel_agent")}
              </Link>
            ))}
          </div>
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1.5 p-1.5">
          <InputGroup className="shrink-0">
            <InputGroupAddon><Search aria-hidden /></InputGroupAddon>
            <InputGroupInput type="search" value={query} onChange={event => setQuery(event.target.value)}
              placeholder={t("search_model_placeholder")} aria-label={t("search_model_placeholder")} />
          </InputGroup>
          <div className="min-h-0 overflow-y-auto overscroll-contain" key={source}>
            {showAuto && <button type="button" className={row} aria-pressed={auto} onClick={() => choose("")}>
              <span className="min-w-0 flex-1">
                {t("auxiliary_text_auto")}
                <span className="block text-xs text-muted-foreground">
                  {first ? t("auxiliary_priority", { target: `${first.sourceLabel} · ${first.label}` }) : t("auxiliary_empty")}
                </span>
              </span>
              {auto && <Check className="size-4 shrink-0 text-primary" />}
            </button>}
            {!auto && !selected && !source && !needle &&
              <p className="wrap-anywhere px-2 py-2 text-xs text-muted-foreground">{value} · {t("auxiliary_unavailable")}</p>}
            {listed.map(({ choice, label, id, sourceLabel }) => (
              <button key={choice.value} type="button" className={row} aria-pressed={choice.value === value}
                onClick={() => choose(choice.value)}>
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium" title={label}>{label}</span>
                  {id && id !== label && <span className="block truncate font-mono text-[11px] text-muted-foreground" title={id}>{id}</span>}
                  {(!source || needle) && <span className="block truncate text-xs text-muted-foreground">{sourceLabel}</span>}
                </span>
                <Capabilities choice={choice} />
                {choice.value === value && <Check className="size-4 shrink-0 text-primary" />}
              </button>
            ))}
            {!showAuto && !listed.length && <p className="p-2 text-xs text-muted-foreground">{t("agent_picker_no_match")}</p>}
          </div>
        </div>
      </div>
    </PopoverContent>
  </Popover>;
}
