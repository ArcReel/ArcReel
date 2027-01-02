import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import type { CredentialSecretField, ProviderCredential } from "@/types";

import { CredentialList } from "./CredentialList";

const BASE_URL_LABEL = "接口地址（可选）";
const API_KEY_FIELDS: CredentialSecretField[] = [{ key: "api_key", label: "API Key" }];

const mockCred = (overrides: Partial<ProviderCredential> = {}): ProviderCredential => ({
  id: 1,
  provider: "dashscope",
  name: "默认账号",
  api_key_masked: "sk-x…abcd",
  credentials_filename: null,
  base_url: null,
  is_active: false,
  created_at: "2026-06-01T00:00:00Z",
  ...overrides,
});

function renderList({
  providerId = "dashscope",
  supportsBaseUrl = false,
  secretFields = API_KEY_FIELDS,
  secretFieldGroups = [secretFields.map((f) => f.key)],
  onChanged,
}: {
  providerId?: string;
  supportsBaseUrl?: boolean;
  secretFields?: CredentialSecretField[];
  secretFieldGroups?: string[][];
  onChanged?: () => void;
} = {}) {
  return render(
    <CredentialList
      providerId={providerId}
      supportsBaseUrl={supportsBaseUrl}
      secretFields={secretFields}
      secretFieldGroups={secretFieldGroups}
      onChanged={onChanged}
    />,
  );
}

async function openAddDialog() {
  fireEvent.click(await screen.findByRole("button", { name: "添加密钥" }));
  return screen.findByRole("dialog", { name: "添加密钥" });
}

async function openEditDialog(name: string) {
  fireEvent.click(await screen.findByRole("button", { name: `「${name}」的更多操作` }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "编辑" }));
  return screen.findByRole("dialog", { name: "编辑密钥" });
}

describe("pages/CredentialList", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("clears a failed deletion when reopening the same credential", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [mockCred()] });
    vi.spyOn(API, "deleteCredential").mockRejectedValue(new Error("删除失败"));
    renderList();
    async function openDelete() {
      fireEvent.click(await screen.findByRole("button", { name: "「默认账号」的更多操作" }));
      fireEvent.click(await screen.findByRole("menuitem", { name: "删除" }));
      return within(await screen.findByRole("alertdialog"));
    }
    const dialog = await openDelete();
    fireEvent.click(dialog.getByRole("button", { name: "删除" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("删除失败");
    fireEvent.click(dialog.getByRole("button", { name: "取消" }));
    const reopened = await openDelete();
    expect(reopened.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("does not offer save-and-leave for a whitespace-only name", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    render(
      <LeaveGuardProvider>
        <CredentialList providerId="dashscope" supportsBaseUrl={false} secretFields={API_KEY_FIELDS}
          secretFieldGroups={[["api_key"]]} />
      </LeaveGuardProvider>,
    );
    const dialog = within(await openAddDialog());
    fireEvent.change(dialog.getByLabelText("名称"), { target: { value: "   " } });
    fireEvent.change(dialog.getByLabelText("密钥"), { target: { value: "sk-valid" } });
    fireEvent.click(dialog.getByRole("button", { name: "取消" }));
    const leave = within(await screen.findByRole("alertdialog"));
    expect(leave.queryByRole("button", { name: "保存并离开" })).not.toBeInTheDocument();
  });

  it("validates base_url on save-and-leave and keeps input open when invalid", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    const create = vi.spyOn(API, "createCredential").mockResolvedValue(mockCred());
    render(
      <LeaveGuardProvider>
        <CredentialList
          providerId="dashscope"
          supportsBaseUrl={true}
          secretFields={API_KEY_FIELDS}
          secretFieldGroups={[["api_key"]]}
        />
      </LeaveGuardProvider>,
    );
    const dialog = within(await openAddDialog());
    await user.type(dialog.getByLabelText("名称"), "新凭证");
    await user.type(dialog.getByLabelText("密钥"), "sk-valid");
    await user.type(dialog.getByLabelText(BASE_URL_LABEL), "not-a-url");
    await user.click(dialog.getByRole("button", { name: "取消" }));

    const leave = within(await screen.findByRole("alertdialog"));
    await user.click(leave.getByRole("button", { name: "保存并离开" }));
    expect(create).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(dialog.getByLabelText(BASE_URL_LABEL)).toHaveValue("not-a-url");
  });
});

describe("pages/CredentialList two-secret (Kling)", () => {
  const KLING_SECRET_FIELDS = [
    { key: "access_key", label: "Access Key" },
    { key: "secret_key", label: "Secret Key" },
  ];
  const KLING_CRED = mockCred({
    id: 7,
    provider: "kling",
    name: "可灵账号",
    api_key_masked: null,
    access_key_masked: "AKfa…5678",
    secret_key_masked: "SKse…4321",
    is_active: true,
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("submits both secrets on create, trimmed", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    const createSpy = vi.spyOn(API, "createCredential").mockResolvedValue({} as never);
    renderList({ providerId: "kling", secretFields: KLING_SECRET_FIELDS });

    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "可灵账号" } });
    fireEvent.change(within(dialog).getByLabelText("Access Key"), { target: { value: "  AK-1\n" } });
    fireEvent.change(within(dialog).getByLabelText("Secret Key"), { target: { value: "\tSK-1 " } });
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));

    await vi.waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        "kling",
        expect.objectContaining({ name: "可灵账号", access_key: "AK-1", secret_key: "SK-1" }),
      );
    });
  });

  it("does not overwrite a stored secret with a whitespace-only edit", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [KLING_CRED] });
    const updateSpy = vi.spyOn(API, "updateCredential").mockResolvedValue({} as never);
    renderList({ providerId: "kling", secretFields: KLING_SECRET_FIELDS });

    const dialog = await openEditDialog("可灵账号");
    fireEvent.change(within(dialog).getByLabelText("Secret Key"), { target: { value: "   " } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存" }));

    await vi.waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(updateSpy).not.toHaveBeenCalled();
  });
});

describe("pages/CredentialList credential groups (api_key OR access_key+secret_key)", () => {
  const KLING_SECRET_FIELDS = [
    { key: "api_key", label: "API Key" },
    { key: "access_key", label: "Access Key" },
    { key: "secret_key", label: "Secret Key" },
  ];
  const KLING_SECRET_FIELD_GROUPS = [["api_key"], ["access_key", "secret_key"]];

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
  });

  const renderKling = () =>
    renderList({ providerId: "kling", secretFields: KLING_SECRET_FIELDS, secretFieldGroups: KLING_SECRET_FIELD_GROUPS });

  it.each([
    { filled: { "密钥": "sk-api-1" }, expected: { api_key: "sk-api-1" } },
    { filled: { "Access Key": "AK-1", "Secret Key": "SK-1" }, expected: { access_key: "AK-1", secret_key: "SK-1" } },
  ])("submits when one group is complete: $expected", async ({ filled, expected }) => {
    const createSpy = vi.spyOn(API, "createCredential").mockResolvedValue({} as never);
    renderKling();

    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "可灵账号" } });
    for (const [label, value] of Object.entries(filled)) {
      fireEvent.change(within(dialog).getByLabelText(label), { target: { value } });
    }
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));

    await vi.waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith("kling", expect.objectContaining({ name: "可灵账号", ...expected }));
    });
  });

  it("rejects submit when no group is fully filled", async () => {
    const createSpy = vi.spyOn(API, "createCredential").mockResolvedValue({} as never);
    renderKling();

    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "可灵账号" } });
    fireEvent.change(within(dialog).getByLabelText("Access Key"), { target: { value: "AK-1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));

    expect(await within(dialog).findByText("请至少完整填写一组鉴权字段")).toBeInTheDocument();
    expect(createSpy).not.toHaveBeenCalled();
  });
});

describe("pages/CredentialList connectivity diagnostics, auto-verify and race protection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("discards stale in-flight test responses when a newer test starts or when the credential is edited", async () => {
    const cred = mockCred({ id: 5, provider: "openai", name: "测试账号", is_active: true });
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [cred] });
    vi.spyOn(API, "updateCredential").mockResolvedValue();

    const first = createDeferred<{
      success: boolean;
      operation: "list_models";
      latency_ms: number;
      error_code: "auth_failed" | null;
      message: string;
    }>();
    const second = createDeferred<{
      success: boolean;
      operation: "list_models";
      latency_ms: number;
      error_code: null;
      message: string;
    }>();
    const third = createDeferred<{
      success: boolean;
      operation: "list_models";
      latency_ms: number;
      error_code: "timeout";
      message: string;
    }>();

    vi.spyOn(API, "checkProviderConnectivity")
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise)
      .mockReturnValueOnce(third.promise);

    renderList({ providerId: "openai" });
    const testBtn = await screen.findByRole("button", { name: "检查 测试账号 连通性" });

    fireEvent.click(testBtn);
    fireEvent.click(testBtn);

    await act(async () => {
      second.resolve({
        success: true,
        operation: "list_models",
        latency_ms: 55,
        error_code: null,
        message: "最新结果成功",
      });
    });
    expect(await screen.findByText("最新结果成功")).toBeInTheDocument();

    await act(async () => {
      first.resolve({
        success: false,
        operation: "list_models",
        latency_ms: 999,
        error_code: "auth_failed",
        message: "过期失败响应",
      });
    });
    expect(screen.queryByText("过期失败响应")).not.toBeInTheDocument();
    expect(screen.getByText("最新结果成功")).toBeInTheDocument();

    fireEvent.click(testBtn);
    const editDialog = await openEditDialog("测试账号");
    fireEvent.change(within(editDialog).getByLabelText("密钥"), { target: { value: "sk-updated" } });
    fireEvent.click(within(editDialog).getByRole("button", { name: "保存" }));
    await vi.waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await act(async () => {
      third.resolve({
        success: false,
        operation: "list_models",
        latency_ms: 500,
        error_code: "timeout",
        message: "编辑前的超时结果",
      });
    });
    expect(screen.queryByText("编辑前的超时结果")).not.toBeInTheDocument();
  });
});
