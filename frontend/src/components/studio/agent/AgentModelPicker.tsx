import { useState } from "react";
import { Shield } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { InputGroupButton } from "@/components/ui/input-group";
import { ALL_PERMISSION_MODES, type PermissionMode } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentModelSelector, type ComposerSelectorProps } from "./AgentModelSelector";

export type AgentModelPickerProps = ComposerSelectorProps;

/** 权限芯片只写实际生效的档位；切换菜单说明每档含义，并给出引擎不支持时的回退原因。 */
function PermissionChip({
  sessionConfig,
  disabled,
  onSwitchConfig,
}: Pick<AgentModelPickerProps, "sessionConfig" | "disabled" | "onSwitchConfig">) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  if (disabled && open) setOpen(false);
  const currentMode: PermissionMode = sessionConfig?.permission_mode ?? "auto";
  const caps = sessionConfig?.capabilities;
  const supported = (mode: PermissionMode) =>
    (caps?.supported_permission_modes ?? ALL_PERMISSION_MODES).includes(mode) &&
    (mode !== "approval-required" || (caps?.enforces_approval_required ?? true));
  const modeName = (mode: PermissionMode) => t(`dashboard:agent_permission_mode_${mode.replace(/-/g, "_")}`);
  const label = t("dashboard:agent_permission_mode_label", { mode: modeName(currentMode) });
  // 「每次审批」在不能拦截的引擎上按安全策略拒绝启动（不降级），发送前就在这里说明。
  const blocked = Boolean(caps) && !supported(currentMode);
  const note = sessionConfig?.permission_fallback_reason
    ? sessionConfig.permission_fallback_reason === "root_prohibits_full_access"
      ? t("dashboard:agent_permission_fallback_root")
      : t("dashboard:agent_permission_fallback")
    : blocked
      ? t("dashboard:agent_permission_current_unsupported", { mode: modeName(currentMode) })
      : null;

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger
        render={
          <InputGroupButton
            size="xs"
            disabled={disabled || Boolean(sessionConfig?.connection_missing)}
            aria-label={label}
            title={label}
            data-testid="agent-permission-chip"
            className="max-w-32 shrink"
          />
        }
      >
        <Shield className={cn("size-3 shrink-0", note ? "text-warn" : "text-muted-foreground")} aria-hidden />
        <span className="min-w-0 truncate @max-[22rem]/agent:sr-only">{modeName(currentMode)}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="end" className="w-72" data-testid="agent-permission-menu">
        {note && (
          <p role="note" className="px-2 pt-1.5 pb-1 text-xs text-warn">
            {note}
          </p>
        )}
        <DropdownMenuGroup label={t("dashboard:agent_permission_title")}>
          <DropdownMenuRadioGroup
            value={currentMode}
            onValueChange={(next: string) => {
              if (next !== currentMode) voidCall(onSwitchConfig({ permission_mode: next as PermissionMode }));
            }}
          >
            {ALL_PERMISSION_MODES.filter(supported).map((mode) => (
              <DropdownMenuRadioItem key={mode} value={mode} closeOnClick className="items-start">
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span>{modeName(mode)}</span>
                  <span className="text-xs text-muted-foreground">
                    {t(`dashboard:agent_permission_desc_${mode.replace(/-/g, "_")}`)}
                  </span>
                </span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export default function AgentModelPicker(props: AgentModelPickerProps) {
  return (
    <div className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden text-foreground">
      <AgentModelSelector mode="composer" {...props} />
      <PermissionChip
        sessionConfig={props.sessionConfig}
        disabled={props.disabled || props.switching}
        onSwitchConfig={props.onSwitchConfig}
      />
    </div>
  );
}
