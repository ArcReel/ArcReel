import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import type { ProviderAssetLink, ProviderAssetLinkPanel } from "@/types";

import { LINK_POLL_INTERVAL_MS, ProviderAssetUploadDialog } from "./ProviderAssetUploadDialog";

function link(overrides: Partial<ProviderAssetLink> = {}): ProviderAssetLink {
  return {
    id: 11,
    content_version_id: "cv-a",
    version: 2,
    account_id: 7,
    scope_key: "scope-7",
    site: "volcengine",
    region: "cn-beijing",
    provider_project_name: "film",
    state: "pending",
    selected: true,
    usable: false,
    provider_asset_id: null,
    error_code: null,
    error_message: null,
    check_error: null,
    polling: true,
    created_at: null,
    submitted_at: null,
    settled_at: null,
    ...overrides,
  };
}

function panel(links: ProviderAssetLink[], overrides: Partial<ProviderAssetLinkPanel> = {}): ProviderAssetLinkPanel {
  return {
    content_version: { id: "cv-a", version: 2, digest: "d" },
    object_storage_configured: true,
    accounts: [{ id: 7, scope_key: "scope-7", name: "主账号", site: "volcengine", region: "cn-beijing", project_name: "film" }],
    links,
    ...overrides,
  };
}

function renderDialog() {
  return render(
    <ProviderAssetUploadDialog open onOpenChange={() => {}} projectName="demo" resourceType="characters" resourceId="Alice" />,
  );
}

describe("ProviderAssetUploadDialog", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("轮询一次失败后仍会继续获取最终状态", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.spyOn(API, "getProviderAssetLinks")
      .mockResolvedValueOnce(panel([link({ state: "processing" })]))
      .mockRejectedValueOnce(new Error("temporary network failure"))
      .mockResolvedValue(panel([link({ state: "active", usable: true, provider_asset_id: "asset-1", polling: false })]));
    renderDialog();
    expect(await screen.findByText("供应商处理中")).toBeInTheDocument();
    await act(async () => vi.advanceTimersByTimeAsync(LINK_POLL_INTERVAL_MS));
    expect(screen.getByText("供应商处理中")).toBeInTheDocument();
    await act(async () => vi.advanceTimersByTimeAsync(LINK_POLL_INTERVAL_MS));
    expect(screen.getByText("可用")).toBeInTheDocument();
  });

  it("账号换成另一个云账号的 Access Key 后，旧关联单列为历史范围，账号行可以重新上传", async () => {
    vi.spyOn(API, "getProviderAssetLinks").mockResolvedValue(
      panel([link({ state: "active", usable: true, polling: false, provider_asset_id: "TEST-asset-a" })], {
        accounts: [{ id: 7, scope_key: "scope-7-new-key", name: "主账号", site: "volcengine", region: "cn-beijing", project_name: "film" }],
      }),
    );

    renderDialog();
    expect(await screen.findByText("账号范围已变更或账号已删除")).toBeInTheDocument();
    expect(screen.getByText("未关联")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "上传到火山素材库" })).toBeEnabled();
  });
});
