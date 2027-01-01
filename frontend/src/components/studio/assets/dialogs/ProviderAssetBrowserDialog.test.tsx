import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API, ApiRequestError } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { AssetLibraryAccountList, ProviderAssetImportResult, ProviderAssetPage } from "@/types";

import { ProviderAssetBrowserDialog } from "./ProviderAssetBrowserDialog";

const ACCOUNTS: AssetLibraryAccountList = {
  sites: [{ id: "volcengine", regions: ["cn-beijing"] }],
  default_project_name: "default",
  accounts: [
    {
      id: 7,
      site: "volcengine",
      name: "主账号",
      region: "cn-beijing",
      project_name: "film",
      access_key_id_masked: "TEST…0001",
      secret_access_key_masked: "ctrl…0001",
      created_at: "2026-11-01T00:00:00Z",
    },
  ],
};

function page(number: number, total: number): ProviderAssetPage {
  return {
    items: [
      {
        id: `asset-${number}-a`,
        name: `主角正面 ${number}`,
        asset_type: "Image",
        status: "active",
        error_code: null,
        created_at: null,
      },
      {
        id: `asset-${number}-b`,
        name: "",
        asset_type: "Image",
        status: "failed",
        error_code: "InputImageSensitiveContentDetected",
        created_at: null,
      },
    ],
    total,
    page: number,
    page_size: 20,
  };
}

function renderDialog(props: Partial<React.ComponentProps<typeof ProviderAssetBrowserDialog>> = {}) {
  return render(
    <ProviderAssetBrowserDialog
      open
      onOpenChange={() => {}}
      projectName="demo"
      resourceType="characters"
      resourceId="林夕"
      onImported={async () => "success"}
      checkBusy={() => false}
      onImportingChange={() => {}}
      {...props}
    />,
  );
}

const IMPORTED: ProviderAssetImportResult = {
  content_version: { id: "cv-2", version: 2, digest: "d" },
  link: {
    id: 11,
    content_version_id: "cv-2",
    version: 2,
    account_id: 7,
    scope_key: "scope-7",
    site: "volcengine",
    region: "cn-beijing",
    provider_project_name: "film",
    state: "active",
    selected: true,
    usable: true,
    provider_asset_id: "asset-1-a",
    error_code: null,
    error_message: null,
    check_error: null,
    polling: false,
    created_at: null,
    submitted_at: null,
    settled_at: null,
  },
};

describe("ProviderAssetBrowserDialog", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(API, "listAssetLibraryAccounts").mockResolvedValue(ACCOUNTS);
  });

  it("切换账号后清除上一账号的导入错误", async () => {
    vi.mocked(API.listAssetLibraryAccounts).mockResolvedValue({
      ...ACCOUNTS,
      accounts: [...ACCOUNTS.accounts, { ...ACCOUNTS.accounts[0], id: 8, name: "新账号" }],
    });
    vi.spyOn(API, "listProviderAssets").mockImplementation(async (id) => {
      const result = page(1, 2);
      result.items[0].name = id === 7 ? "主角正面" : "新账号素材";
      return result;
    });
    vi.spyOn(API, "importProviderAsset").mockRejectedValue(new Error("主账号导入失败"));
    const user = userEvent.setup();
    renderDialog();
    await user.click(await screen.findByRole("button", { name: "选择 主角正面" }));
    expect(await screen.findByText("主账号导入失败")).toBeVisible();
    await user.click(screen.getByRole("combobox"));
    await user.click(await screen.findByRole("option", { name: /新账号/ }));
    expect(await screen.findByRole("button", { name: "选择 新账号素材" })).toBeVisible();
    expect(screen.queryByText("主账号导入失败")).not.toBeInTheDocument();
  });

  it.each([
    ["成功", (d: ReturnType<typeof createDeferred<ProviderAssetImportResult>>) => d.resolve(IMPORTED), "供应商素材已导入项目「demo」，成为第 2 版", "success"],
    [
      "失败",
      (d: ReturnType<typeof createDeferred<ProviderAssetImportResult>>) =>
        d.reject(new ApiRequestError("这个素材还不可用，没有导入。", null, 422)),
      "供应商素材未导入项目「demo」，原选中的图片不变：这个素材还不可用，没有导入。",
      "error",
    ],
    [
      "网关超时",
      (d: ReturnType<typeof createDeferred<ProviderAssetImportResult>>) =>
        d.reject(new ApiRequestError("请求失败", null, 504)),
      "无法确认供应商素材是否已导入项目「demo」：导入期间没有收到服务端的确定结果。回到该项目查看版本历史，确认没有新版本后再重新选择。",
      "warning",
    ],
    [
      "连接中断",
      (d: ReturnType<typeof createDeferred<ProviderAssetImportResult>>) => d.reject(new TypeError("Failed to fetch")),
      "无法确认供应商素材是否已导入项目「demo」：导入期间没有收到服务端的确定结果。回到该项目查看版本历史，确认没有新版本后再重新选择。",
      "warning",
    ],
  ] as const)("导入在途时离开页面，%s的结果改用提示告知", async (_label, settle, text, kind) => {
    vi.spyOn(API, "listProviderAssets").mockResolvedValue(page(1, 2));
    const imported = createDeferred<ProviderAssetImportResult>();
    vi.spyOn(API, "importProviderAsset").mockReturnValue(imported.promise);
    const pushToast = vi.spyOn(useAppStore.getState(), "pushToast");
    const onImported = vi.fn();
    const onImportingChange = vi.fn();
    const user = userEvent.setup();
    const { unmount } = renderDialog({ onImported, onImportingChange });
    await user.click(await screen.findByRole("button", { name: "选择 主角正面 1" }));

    unmount();
    await act(async () => {
      settle(imported);
      await imported.promise.catch(() => undefined);
    });

    expect(pushToast).toHaveBeenCalledWith(text, kind);
    expect(onImported).not.toHaveBeenCalled();
    expect(onImportingChange).toHaveBeenLastCalledWith(false);
  });
});
