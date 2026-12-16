import { Bot, CircleHelp } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { AgentMarker } from "./useCanvasAgentMarkers";

export function CanvasAgentMarker({ status }: { status?: AgentMarker }) {
  const { t } = useTranslation("dashboard");
  if (!status) return null;
  const waiting = status === "waiting";
  const Icon = waiting ? CircleHelp : Bot;
  const title = t(waiting ? "studio_session_status_attention" : "studio_session_status_running");
  return <span data-agent-state={status} title={title} role="img" aria-label={title}
    className={waiting ? "rounded bg-amber-300 text-black" : "rounded bg-primary text-primary-foreground"}>
    <Icon aria-hidden className="size-4 p-0.5" />
  </span>;
}
