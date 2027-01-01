import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { createDeferred } from "@/test/deferred";
import type { AssetLibraryAccount, AssetLibraryAccountList, AssetLibraryBindableCredential } from "@/types";

import { AssetLibrarySection } from "./AssetLibrarySection";

const ACCOUNTS: AssetLibraryAccountList = {
  sites: [
    { id: "volcengine", regions: ["cn-beijing"] },
    { id: "byteplus", regions: ["ap-southeast-1"] },
  ],
  default_project_name: "default",
  accounts: [
    {
      id: 7,
      site: "volcengine",
      name: "主账号",
      region: "cn-beijing",
      project_name: "film",
      access_key_id_masked: "TEST…acct",
      secret_access_key_masked: "ctrl…acct",
      created_at: "2026-11-01T00:00:00Z",
    },
  ],
};

function renderGuarded() {
  const location = memoryLocation({ path: "/", record: true });
  render(
    <Router hook={location.hook}>
      <LeaveGuardProvider>
        <AssetLibrarySection />
      </LeaveGuardProvider>
    </Router>,
  );
}

const STALE_BINDING: AssetLibraryBindableCredential = {
  credential_type: "builtin",
  credential_id: 3,
  provider: "ark",
  name: "Ark 主 Key",
  api_key_masked: "ark-…cdef",
  endpoint: "https://ark.cn-beijing.volces.com/api/v3",
  binding: { account_id: 7, status: "needs_confirmation" },
};

describe("AssetLibrarySection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(API, "listAssetLibraryAccounts").mockResolvedValue(ACCOUNTS);
    vi.spyOn(API, "listAssetLibraryBindings").mockResolvedValue({ credentials: [STALE_BINDING] });
  });

  it("账号保存期间锁定草稿，失败后可以继续修改", async () => {
    const user = userEvent.setup();
    const pending = createDeferred<AssetLibraryAccount>();
    vi.spyOn(API, "updateAssetLibraryAccount").mockReturnValue(pending.promise);
    renderGuarded();
    await user.click(await screen.findByRole("button", { name: "「主账号」的更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
    const dialog = within(await screen.findByRole("dialog"));
    const name = dialog.getByLabelText("名称");
    await user.type(name, "2");
    await user.click(dialog.getByRole("button", { name: "保存" }));
    expect(name).toBeDisabled();
    expect(dialog.getByDisplayValue("film")).toBeDisabled();
    expect(dialog.getByRole("combobox")).toBeDisabled();
    expect(dialog.getByLabelText("Access Key ID")).toBeDisabled();
    expect(dialog.getByLabelText("Secret Access Key")).toBeDisabled();
    pending.reject(new Error("保存失败"));
    expect(await dialog.findByRole("alert")).toHaveTextContent("保存失败");
    expect(name).toBeEnabled();
  });

  it("重新打开同一账号的删除确认时清除上次失败信息", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "deleteAssetLibraryAccount").mockRejectedValue(new Error("删除失败"));
    renderGuarded();
    const open = async () => {
      await user.click(await screen.findByRole("button", { name: "「主账号」的更多操作" }));
      await user.click(await screen.findByRole("menuitem", { name: "删除" }));
      return within(await screen.findByRole("alertdialog"));
    };
    const dialog = await open();
    await user.click(dialog.getByRole("button", { name: "删除" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("删除失败");
    await user.click(dialog.getByRole("button", { name: "取消" }));
    expect((await open()).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("账号对话框有未填完的修改时，关闭先经离开拦截询问", async () => {
    const user = userEvent.setup();
    renderGuarded();
    await user.click(await screen.findByRole("button", { name: "添加账号" }));
    const dialog = await screen.findByRole("dialog", { name: "添加账号" });
    await user.type(within(dialog).getByLabelText("名称"), "备用账号");

    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    const guard = await screen.findByRole("alertdialog");
    await user.click(within(guard).getByRole("button", { name: "继续编辑" }));
    expect(within(screen.getByRole("dialog", { name: "添加账号" })).getByLabelText("名称")).toHaveValue("备用账号");

    await user.click(within(screen.getByRole("dialog", { name: "添加账号" })).getByRole("button", { name: "取消" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "放弃修改" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "添加账号" })).not.toBeInTheDocument());
  });
});
