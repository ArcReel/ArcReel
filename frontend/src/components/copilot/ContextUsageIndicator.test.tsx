import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { ContextUsageIndicator } from "./ContextUsageIndicator";

import { formatCompactTokens } from "./context-usage-format";

describe("ContextUsageIndicator", () => {
  it("formats compact token counts cleanly", () => {
    expect(formatCompactTokens(850)).toBe("850");
    expect(formatCompactTokens(1_000)).toBe("1k");
    expect(formatCompactTokens(12_500)).toBe("12.5k");
    expect(formatCompactTokens(180_000)).toBe("180k");
    expect(formatCompactTokens(475_000)).toBe("475k");
    expect(formatCompactTokens(1_000_000)).toBe("1M");
    expect(formatCompactTokens(1_250_000)).toBe("1.3M");
  });

  it("renders nothing when contextUsage is null", () => {
    const { container } = render(
      <TooltipProvider delay={0}>
        <ContextUsageIndicator contextUsage={null} />
      </TooltipProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders progress ring and shows used/remaining percentage and tokens on hover", async () => {
    const user = userEvent.setup();
    render(
      <TooltipProvider delay={0}>
        <ContextUsageIndicator
          contextUsage={{
            source: "sdk_context_usage",
            model: "claude-sonnet-4-6",
            used_tokens: 180_000,
            max_tokens: 475_000,
            percentage: 37.89,
          }}
        />
      </TooltipProvider>,
    );

    const trigger = screen.getByTestId("agent-context-usage-trigger");
    expect(screen.getByTestId("agent-context-usage-ring")).toBeInTheDocument();

    await user.hover(trigger);

    const tooltip = await screen.findByTestId("agent-context-usage-tooltip");
    expect(tooltip).toHaveTextContent("上下文窗口");
    expect(tooltip).toHaveTextContent("38% 已用（剩余 62%）");
    expect(tooltip).toHaveTextContent("已用 180k / 共 475k");
  });

  it("hides percentage ring and shows only used tokens when context limit is unknown", async () => {
    const user = userEvent.setup();
    render(
      <TooltipProvider delay={0}>
        <ContextUsageIndicator
          contextUsage={{
            source: "main_turn_fallback",
            model: "custom-unlisted-v1",
            used_tokens: 12_500,
            max_tokens: null,
            percentage: null,
          }}
        />
      </TooltipProvider>,
    );

    expect(screen.queryByTestId("agent-context-usage-ring")).not.toBeInTheDocument();
    const trigger = screen.getByTestId("agent-context-usage-unknown-trigger");
    expect(trigger).toHaveTextContent("12.5k");
    expect(trigger).not.toHaveTextContent("%");

    await user.hover(trigger);

    const tooltip = await screen.findByTestId("agent-context-usage-tooltip");
    expect(tooltip).toHaveTextContent("上下文窗口");
    expect(tooltip).toHaveTextContent("已用 12.5k tokens");
    expect(tooltip).toHaveTextContent("当前模型上下文上限未知");
    expect(tooltip).not.toHaveTextContent("%");
  });
});
