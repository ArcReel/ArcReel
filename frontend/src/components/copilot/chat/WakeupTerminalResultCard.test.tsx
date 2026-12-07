import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { WakeupTerminalResultCard } from "./WakeupTerminalResultCard";

it("localizes restart recovery while preserving and wrapping delegated summaries", () => {
  const summary = "https://example.com/" + "a".repeat(200);
  const block = { type: "wakeup_terminal_result" as const, terminal_payload: { summary } };
  const { rerender } = render(<WakeupTerminalResultCard block={block} />);
  expect(screen.getByText(summary)).toHaveClass("wrap-anywhere");
  rerender(<WakeupTerminalResultCard block={{ ...block, reason: "delegated_task_interrupted_on_restart" }} />);
  expect(screen.queryByText(summary)).not.toBeInTheDocument();
  expect(screen.getByText("服务重启导致托管子任务中断，未自动重放，请核对当前状态。")).toBeVisible();
});
