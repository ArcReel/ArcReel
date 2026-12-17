import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";

import { AddCredentialModal } from "./AddCredentialModal";

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("AddCredentialModal", () => {
  it("账号尚未确认时，填写显示名后也不能通过离开提示保存", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "probeAgentOAuth").mockImplementation(() => new Promise(() => {}));
    render(
      <LeaveGuardProvider>
        <AddCredentialModal open onSubmit={vi.fn()} onClose={vi.fn()} />
      </LeaveGuardProvider>,
    );

    await user.type(screen.getByLabelText("显示名"), "Draft");
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "取消" }));
    expect(await screen.findByRole("button", { name: "放弃修改" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "保存并离开" })).not.toBeInTheDocument();
  });

  it("编辑时只重新检测到不同账号也能保存并离开", async () => {
    const user = userEvent.setup();
    const submit = vi.fn().mockResolvedValue(undefined);
    const account = { account_ref: "b", account_label: "Account B", plan_tier: "new" };
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValue({
      ...account, engine_kind: "codex", cli_installed: true, logged_in: true, cli_path: null,
      cli_version: null, auth_method: null, state_dir: null, limits: [], available_models: [],
    });
    render(
      <LeaveGuardProvider>
        <AddCredentialModal
          open
          mode="edit"
          initial={{ engine_kind: "codex", account_ref: "a" }}
          onSubmit={submit}
          onClose={vi.fn()}
        />
      </LeaveGuardProvider>,
    );

    expect(screen.queryByRole("combobox", { name: "Harness" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重新检测" }));
    await screen.findByText(/Account B/);
    await user.click(screen.getByRole("button", { name: "取消" }));
    await user.click(await screen.findByRole("button", { name: "保存并离开" }));
    expect(submit).toHaveBeenCalledWith(expect.objectContaining(account));
  });
});
