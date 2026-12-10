import { useId, type ReactNode } from "react";
import { ArrowUpDown, ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ItemPositionOfTotal } from "@/components/shared/episode-item/ItemPositionOfTotal";
import { TooltipIconButton } from "./TooltipIconButton";

interface ShotDetailHeaderProps {
  segmentId: string;
  index: number;
  total: number;
  meta: ReactNode;
  onMoveEarlier?: () => void;
  onMoveLater?: () => void;
  structureActions?: ReactNode;
  optionsMenu?: ReactNode;
  onPrev: () => void;
  onNext: () => void;
  navDisabled: boolean;
  navDisabledHint?: string;
  notes?: ReactNode;
}

export function ShotDetailHeader({
  segmentId,
  index,
  total,
  meta,
  onMoveEarlier,
  onMoveLater,
  structureActions,
  optionsMenu,
  onPrev,
  onNext,
  navDisabled,
  navDisabledHint,
  notes,
}: ShotDetailHeaderProps) {
  const { t } = useTranslation("dashboard");
  const reorderHintId = useId();
  const canMoveEarlier = !navDisabled && index > 0;
  const canMoveLater = !navDisabled && index < total - 1;
  const reorderDisabled = navDisabled || (!canMoveEarlier && !canMoveLater);

  return (
    <div className="@container/shot-header flex shrink-0 flex-wrap items-center gap-x-2.5 gap-y-1.5 border-b border-border/50 px-5 py-2.5">
      <ItemPositionOfTotal itemId={segmentId} kind="shot" position={index + 1} total={total} />
      {meta}
      <div className="ml-auto flex items-center gap-1">
        {onMoveEarlier && onMoveLater ? (
          <>
            <DropdownMenu>
              <DropdownMenuTrigger
                render={
                  <Button
                    variant="ghost"
                    size="xs"
                    disabled={reorderDisabled}
                    aria-label={t("shot_reorder_menu")}
                    aria-describedby={navDisabledHint ? reorderHintId : undefined}
                    title={navDisabledHint ?? t("shot_reorder_menu")}
                  />
                }
              >
                <ArrowUpDown aria-hidden data-icon="inline-start" />
                <span className="hidden @min-[560px]/shot-header:inline">{t("shot_reorder_menu")}</span>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-auto">
                <DropdownMenuItem disabled={!canMoveEarlier} onClick={onMoveEarlier}>
                  <ChevronUp aria-hidden />
                  {t("shot_move_earlier")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={!canMoveLater} onClick={onMoveLater}>
                  <ChevronDown aria-hidden />
                  {t("shot_move_later")}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            {navDisabledHint ? (
              <span id={reorderHintId} className="sr-only">
                {navDisabledHint}
              </span>
            ) : null}
          </>
        ) : null}
        {structureActions}
        {optionsMenu}
        {notes}
        <span aria-hidden className="mx-0.5 h-4 w-px bg-border" />
        <div
          role="group"
          aria-label={t("shot_shortcut_switch")}
          className="flex items-center rounded-md border border-border/60 bg-muted/30 p-0.5"
        >
          <TooltipIconButton
            label={t("shot_detail_prev")}
            hint={navDisabledHint}
            disabled={navDisabled}
            onClick={onPrev}
            shortcut="K"
          >
            <ChevronLeft aria-hidden />
          </TooltipIconButton>
          <TooltipIconButton
            label={t("shot_detail_next")}
            hint={navDisabledHint}
            disabled={navDisabled}
            onClick={onNext}
            shortcut="J"
          >
            <ChevronRight aria-hidden />
          </TooltipIconButton>
        </div>
      </div>
    </div>
  );
}
