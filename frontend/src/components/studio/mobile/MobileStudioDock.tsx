import { Clapperboard, Film, Menu, SlidersHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { BrandOrb } from "@/components/ui/orb";
import { useAssistantStore } from "@/stores/assistant-store";
import { sessionActivity } from "@/types/agent/assistant";
import { episodeDisplayName } from "@/utils/episode-display";
import { resumeSessionId } from "../agent/useAgentPanelShortcut";
import { StudioStageNavigation } from "../StudioStageNavigation";
import { warmAgentPanel, warmStudioStage } from "../studio-stage-chunks";
import { useStudio, useStudioProject } from "../studio-context";
import { switchEpisode } from "../studio-location";
import { entryEpisode, useStudioStore } from "../studio-store";

function useSessionActivity() {
  const running = useAssistantStore(s => s.sessions.some(row => sessionActivity(row) === "running"));
  const waiting = useAssistantStore(s => s.sessions.some(row => sessionActivity(row) === "waiting"));
  return { running, waiting };
}

const action = "relative size-11 rounded-xl aria-pressed:bg-primary/12 aria-pressed:text-primary";
const dot = "absolute top-1.5 right-1.5 size-2 rounded-full ring-2 ring-background";

export function MobileSidebarTrigger() {
  const { t } = useTranslation("dashboard");
  const setOverlay = useStudioStore(s => s.setMobileOverlay);
  const { running, waiting } = useSessionActivity();
  return (
    <Button variant="ghost" size="icon" className="relative size-10" data-testid="mobile-sidebar-trigger"
      aria-label={t("studio_sidebar_expand")} aria-haspopup="dialog" onClick={() => setOverlay("sidebar")}>
      <Menu aria-hidden className="size-5" />
      {(waiting || running) && <span aria-hidden className={`${dot} ${waiting ? "bg-warn" : "bg-primary"}`} />}
    </Button>
  );
}

function BackToWorkbench() {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const episodes = useStudioProject()?.episodes ?? [];
  const episode = entryEpisode(location.project, episodes);
  const setOverlay = useStudioStore(s => s.setMobileOverlay);
  return (
    <div className="min-w-0 flex-1">
      <Button variant="secondary" className="h-11 max-w-full rounded-full px-3"
        onPointerEnter={episode === null ? undefined : () => warmStudioStage(location.stage)}
        onFocus={episode === null ? undefined : () => warmStudioStage(location.stage)}
        onClick={() => episode === null ? setOverlay("sidebar") : go(switchEpisode(location, episode))}>
        {episode === null ? <Menu aria-hidden /> : <Clapperboard aria-hidden />}
        <span className="truncate">{episode === null ? t("studio_sidebar_label") : episodeDisplayName(episodes, episode, t, true)}</span>
      </Button>
    </div>
  );
}

export function MobileStudioDock() {
  const { t } = useTranslation("dashboard");
  const { location, layout, openSession } = useStudio();
  const overlay = useStudioStore(s => s.mobileOverlay);
  const setOverlay = useStudioStore(s => s.setMobileOverlay);
  const { running, waiting } = useSessionActivity();
  return (
    <div className="pb-safe shrink-0" data-testid="mobile-studio-dock">
      <div className="glass-surface mx-2 my-1.5 flex items-center gap-1 rounded-2xl p-1">
        {location.view === "workbench" && location.episode !== null ? <StudioStageNavigation /> : <BackToWorkbench />}
        {layout.bin === "sheet" && (
          <Button variant="ghost" size="icon" className={action} data-testid="mobile-bin-trigger"
            aria-label={t("studio_bin")} aria-haspopup="dialog" aria-pressed={overlay === "bin"} onClick={() => setOverlay("bin")}>
            <Film aria-hidden className="size-5" />
          </Button>
        )}
        {layout.inspector !== "off" && (
          <Button variant="ghost" size="icon" className={action} data-testid="mobile-inspector-trigger"
            aria-label={t(location.view === "source" ? "source_open_overview" : "studio_inspector_open")}
            aria-haspopup="dialog" aria-pressed={overlay === "inspector"} onClick={() => setOverlay("inspector")}>
            <SlidersHorizontal aria-hidden className="size-5" />
          </Button>
        )}
        <Button variant="ghost" size="icon" className={action} data-testid="mobile-agent-trigger"
          aria-label={t("studio_agent_panel")} aria-haspopup="dialog" aria-pressed={location.session !== null}
          onPointerEnter={warmAgentPanel} onFocus={warmAgentPanel}
          onClick={() => openSession(resumeSessionId())}>
          <BrandOrb size="sm" busy={running} />
          {waiting && <span aria-hidden className={`${dot} bg-warn`} />}
        </Button>
      </div>
    </div>
  );
}
