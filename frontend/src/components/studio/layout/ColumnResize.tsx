import { useWindowChrome } from "@/desktop/host";
import { useTranslation } from "react-i18next";
import { ResizeHandle } from "@/components/ui/resize-handle";
import { useStudio } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { STUDIO_COLUMN_WIDTHS as W } from "./plan-layout";

export function ColumnResize({ column }: { column: "agent" | "inspector" }) {
  const chrome = useWindowChrome();
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  const setWidth = useStudioStore((s) => s.setColumnWidth);
  const agent = column === "agent";
  const { gap, scale } = layout;
  // Keep the hit zone inside the gutter, independent of each pane's scrolling and clipping.
  const position = agent ? { left: layout.leftGutter + layout.sidebarPx + layout.agentPx + 1.5 * gap - 3.5 }
    : { right: layout.inspectorPx + gap / 2 - 3.5 };
  return (
    <div className="absolute inset-y-0 z-[6] w-[7px]" style={agent ? { ...position, top: chrome ? 50 : gap, bottom: gap } : position}>
      <ResizeHandle label={t(agent ? "studio_agent_panel" : "studio_inspector")} name={column}
        edge={agent ? "right" : "left"} width={agent ? layout.agentPx : layout.inspectorPx}
        min={Math.round((agent ? W.agentMin : layout.inspectorMin) * scale)}
        max={Math.round((agent ? W.agentMax : W.inspectorMax) * scale)}
        onResize={(value) => setWidth(column, value === null ? null : Math.round(value / scale))} />
    </div>
  );
}
