import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import "@/i18n";

import type { PendingApproval } from "@/types";
import { AgentApprovalCard } from "./AgentApprovalCard";

function makeApproval(overrides: Partial<PendingApproval> = {}): PendingApproval {
  return {
    approval_id: "apr-1",
    session_id: "sess-1",
    category: "file_write",
    tool_name: "Edit",
    title: "Edit file",
    description: "",
    tool_input: { file_path: "notes.md" },
    blocked_path: null,
    decision_reason: "Needs approval",
    tool_use_id: "tu-1",
    created_at: "2026-12-06T00:00:00Z",
    ...overrides,
  };
}

describe("AgentApprovalCard", () => {

  it.each(["generate", "destructive", "command", "mcp_elicitation", "generic"] as const)(
    "only offers a one-time grant for %s",
    (category) => {
      render(<AgentApprovalCard pendingApproval={makeApproval({ category })} responding={false} onRespond={vi.fn()} />);
      expect(screen.queryByRole("button", { name: "本会话都允许" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "允许" })).toBeEnabled();
    },
  );

  it.each(["edit", "file_write"] as const)("offers a session grant for %s alongside allow and deny", (category) => {
    const onRespond = vi.fn();
    render(<AgentApprovalCard pendingApproval={makeApproval({ category })} responding={false} onRespond={onRespond} />);

    fireEvent.click(screen.getByTestId("agent-approval-allow-once"));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "allow_once");

    fireEvent.click(screen.getByRole("button", { name: "本会话都允许" }));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "allow_session");

    fireEvent.click(screen.getByTestId("agent-approval-deny"));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "deny");
  });

  it("shows the question for an MCP elicitation", () => {
    render(<AgentApprovalCard pendingApproval={makeApproval({
      category: "mcp_elicitation", tool_name: "elicitation", tool_input: { message: "Share the project?" },
    })} responding={false} onRespond={vi.fn()} />);
    expect(screen.getByRole("region")).toHaveTextContent("Share the project?");
  });

  it("flags unknown pricing when generation has no estimate request", () => {
    render(<AgentApprovalCard pendingApproval={makeApproval({
      category: "generate", tool_name: "mcp__arcreel__submit_generation", tool_input: { target: "storyboards", episode_id: 1 },
    })} responding={false} onRespond={vi.fn()} />);
    const card = screen.getByRole("region", { name: "待审批操作" });
    expect(card).toHaveTextContent("提交生成");
    expect(card).toHaveTextContent("价格未知");
    expect(card).not.toHaveTextContent(/生成\s*生成|调用参数|episode_1\.json.*}/);
  });
});
