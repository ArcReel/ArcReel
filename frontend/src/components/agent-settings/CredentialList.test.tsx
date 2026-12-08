import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AgentConnection } from "@/types/agent/agent-connection";

import { CredentialList } from "./CredentialList";

const mockCred = (overrides: Partial<AgentConnection> = {}): AgentConnection => ({
  id: 1,
  auth_mode: "oauth",
  billing_mode: "subscription",
  engine_kind: "claude_code",
  preset_id: null,
  display_name: "Claude Pro",
  account_ref: "claude:acct-1",
  account_label: "creator@example.com",
  plan_tier: "pro",
  cli_path: null,
  cli_args: null,
  state_dir: null,
  model: null,
  is_active: false,
  created_at: "2026-05-11T00:00:00Z",
  ...overrides,
});

describe("CredentialList", () => {
  it("calls onActivate when activate clicked", () => {
    const onActivate = vi.fn();
    render(
      <CredentialList
        credentials={[mockCred()]}
        onActivate={onActivate}
        onTest={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "设为生效" }));
    expect(onActivate).toHaveBeenCalledWith(1);
  });

  it("allows deleting an active direct connection and passes the connection to onDelete", () => {
    const onDelete = vi.fn();
    const activeConn = mockCred({ is_active: true });
    render(
      <CredentialList
        credentials={[activeConn]}
        onActivate={vi.fn()}
        onTest={vi.fn()}
        onEdit={vi.fn()}
        onDelete={onDelete}
      />,
    );
    const deleteBtn = screen.getByRole("button", { name: /delete|remove|删除|Xoá/i });
    expect(deleteBtn).toBeEnabled();
    fireEvent.click(deleteBtn);
    expect(onDelete).toHaveBeenCalledWith(activeConn);
  });

  it("renders empty hint when no credentials", () => {
    render(
      <CredentialList
        credentials={[]}
        onActivate={vi.fn()}
        onTest={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.getByText(/还没有智能体接入/)).toBeInTheDocument();
  });

  it("calls onTest with credential id when test clicked", () => {
    const onTest = vi.fn();
    render(
      <CredentialList
        credentials={[mockCred()]}
        onActivate={vi.fn()}
        onTest={onTest}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "测试连接" }));
    expect(onTest).toHaveBeenCalledWith(1);
  });

  it("displays explicit engine badges for oauth and local_acp connections", () => {
    render(
      <CredentialList
        credentials={[
          mockCred({ id: 1, display_name: "Codex Sub", auth_mode: "oauth", engine_kind: "codex" }),
          mockCred({
            id: 2,
            display_name: "Custom CLI",
            auth_mode: "local_acp",
            engine_kind: "acp",
            preset_id: "acp-custom",
            cli_path: "/usr/local/bin/my-acp",
            cli_args: ["--stdio"],
            account_label: null,
            plan_tier: null,
          }),
        ]}
        onActivate={vi.fn()}
        onTest={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.getByText("Codex")).toBeInTheDocument();
    expect(screen.getByText("OAuth 订阅直连")).toBeInTheDocument();
    expect(screen.getByText("本地 ACP 命令")).toBeInTheDocument();
    expect(screen.getByText("/usr/local/bin/my-acp --stdio")).toBeInTheDocument();
  });

  it("calls onEdit with full credential object when edit clicked", () => {
    const onEdit = vi.fn();
    const cred = mockCred();
    render(
      <CredentialList
        credentials={[cred]}
        onActivate={vi.fn()}
        onTest={vi.fn()}
        onEdit={onEdit}
        onDelete={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /edit|编辑|Chỉnh sửa/i }));
    expect(onEdit).toHaveBeenCalledWith(cred);
  });
});
