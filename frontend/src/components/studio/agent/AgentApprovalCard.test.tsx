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
      expect(screen.queryByRole("button", { name: "本会话允许" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "仅本次允许" })).toBeEnabled();
    },
  );

  it("emits allow_once, allow_session, deny, and deny_with_feedback", () => {
    const onRespond = vi.fn();
    render(<AgentApprovalCard pendingApproval={makeApproval()} responding={false} onRespond={onRespond} />);

    fireEvent.click(screen.getByTestId("agent-approval-allow-once"));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "allow_once", undefined);

    fireEvent.click(screen.getByTestId("agent-approval-allow-session"));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "allow_session", undefined);

    fireEvent.click(screen.getByTestId("agent-approval-deny"));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "deny", undefined);

    fireEvent.click(screen.getByTestId("agent-approval-deny-feedback-toggle"));
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "请改用只读工具" } });
    fireEvent.click(screen.getByTestId("agent-approval-deny-feedback-submit"));
    expect(onRespond).toHaveBeenLastCalledWith("apr-1", "deny_with_feedback", "请改用只读工具");
  });
});
