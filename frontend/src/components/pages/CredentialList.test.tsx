import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LeaveGuardProvider, useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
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

  it("shows the Base URL field in the add dialog only when the provider supports it", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    const { unmount } = renderList({ supportsBaseUrl: true });
    expect(within(await openAddDialog()).getByLabelText(BASE_URL_LABEL)).toBeInTheDocument();
    unmount();

    renderList({ providerId: "ark", supportsBaseUrl: false });
    const dialog = await openAddDialog();
    expect(within(dialog).getByLabelText("名称")).toBeInTheDocument();
    expect(within(dialog).queryByLabelText(BASE_URL_LABEL)).not.toBeInTheDocument();
  });

  it("guards billing mode edits and lets the user save before leaving", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [mockCred({ billing_mode: "metered" })] });
    const update = vi.spyOn(API, "updateCredential").mockResolvedValue();
    render(
      <LeaveGuardProvider>
        <CredentialList
          providerId="dashscope"
          supportsBaseUrl={false}
          secretFields={API_KEY_FIELDS}
          secretFieldGroups={[["api_key"]]}
        />
      </LeaveGuardProvider>,
    );
    const dialog = within(await openEditDialog("默认账号"));
    await user.click(dialog.getByRole("combobox", { name: "计费模式" }));
    await user.click(await screen.findByRole("option", { name: "套餐 / 订阅" }));
    await user.click(dialog.getByRole("button", { name: "取消" }));

    const leave = within(await screen.findByRole("alertdialog"));
    await user.click(leave.getByRole("button", { name: "保存并离开" }));
    await vi.waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(update).toHaveBeenCalledWith("dashscope", 1, { billing_mode: "subscription" });

    fireEvent.click(within(await openEditDialog("默认账号")).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it.each([false, true])("preserves the parent edit on cancel (dialog dirty: %s)", async (editDialog) => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    const discard = vi.fn();
    function ParentForm() {
      const [dirty, setDirty] = useState(true);
      useLeaveGuard({
        dirty,
        save: async () => true,
        discard: () => {
          discard();
          setDirty(false);
        },
      });
      return <output>{dirty ? "倍率已修改" : "倍率已重置"}</output>;
    }
    render(
      <LeaveGuardProvider>
        <ParentForm />
        <CredentialList
          providerId="dashscope"
          supportsBaseUrl={false}
          secretFields={API_KEY_FIELDS}
          secretFieldGroups={[["api_key"]]}
        />
      </LeaveGuardProvider>,
    );

    const dialog = within(await openAddDialog());
    if (editDialog) fireEvent.change(dialog.getByLabelText("名称"), { target: { value: "新凭证" } });
    fireEvent.click(dialog.getByRole("button", { name: "取消" }));
    if (editDialog) {
      const leave = within(await screen.findByRole("alertdialog"));
      fireEvent.click(leave.getByRole("button", { name: "放弃修改" }));
    }
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(discard).not.toHaveBeenCalled();
    expect(screen.getByText("倍率已修改")).toBeInTheDocument();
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

  it("supersedes a pending global leave when closing the credential dialog locally", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    const parentDiscard = vi.fn();
    const globalProceed = vi.fn();
    function ParentSavingForm() {
      const [saving, setSaving] = useState(true);
      const confirmLeave = useConfirmLeave();
      useLeaveGuard({
        dirty: true,
        saving,
        save: async () => false,
        discard: parentDiscard,
      });
      return (
        <div>
          <button type="button" onClick={() => confirmLeave(globalProceed)}>
            触发全局离开
          </button>
          <button type="button" onClick={() => setSaving(false)}>
            结束父保存
          </button>
        </div>
      );
    }
    render(
      <LeaveGuardProvider>
        <ParentSavingForm />
        <CredentialList
          providerId="dashscope"
          supportsBaseUrl={false}
          secretFields={API_KEY_FIELDS}
          secretFieldGroups={[["api_key"]]}
        />
      </LeaveGuardProvider>,
    );

    const dialog = within(await openAddDialog());
    fireEvent.change(dialog.getByLabelText("名称"), { target: { value: "新凭证" } });
    fireEvent.click(screen.getByRole("button", { name: "触发全局离开", hidden: true }));
    fireEvent.click(dialog.getByRole("button", { name: "取消" }));
    const leave = within(await screen.findByRole("alertdialog"));
    fireEvent.click(screen.getByRole("button", { name: "结束父保存", hidden: true }));
    await act(async () => {
      await Promise.resolve();
    });
    fireEvent.click(leave.getByRole("button", { name: "放弃修改" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(parentDiscard).not.toHaveBeenCalled();
    expect(globalProceed).not.toHaveBeenCalled();
  });

  it("switches the active key immediately and reports the change", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({
      credentials: [mockCred({ id: 1, name: "主账号", is_active: true }), mockCred({ id: 2, name: "备用账号" })],
    });
    const activateSpy = vi.spyOn(API, "activateCredential").mockResolvedValue();
    const onChanged = vi.fn();
    renderList({ onChanged });

    fireEvent.click(await screen.findByRole("button", { name: "激活 备用账号" }));

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(activateSpy).toHaveBeenCalledWith("dashscope", 2);
  });

  it("deletes a key only after confirming in the alert dialog", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [mockCred()] });
    const deleteSpy = vi.spyOn(API, "deleteCredential").mockResolvedValue();
    const onChanged = vi.fn();
    renderList({ onChanged });

    const openConfirm = async () => {
      fireEvent.click(await screen.findByRole("button", { name: "「默认账号」的更多操作" }));
      fireEvent.click(await screen.findByRole("menuitem", { name: "删除" }));
      return screen.findByRole("alertdialog", { name: "删除密钥「默认账号」？" });
    };

    fireEvent.click(within(await openConfirm()).getByRole("button", { name: "取消" }));
    expect(deleteSpy).not.toHaveBeenCalled();

    fireEvent.click(within(await openConfirm()).getByRole("button", { name: "删除" }));
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(deleteSpy).toHaveBeenCalledWith("dashscope", 1);
  });

  it("keeps the dialog open with the error when adding a key fails", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    vi.spyOn(API, "createCredential").mockRejectedValue(new Error("密钥无效"));
    const onChanged = vi.fn();
    renderList({ onChanged });

    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "主账号" } });
    fireEvent.change(within(dialog).getByLabelText("密钥"), { target: { value: "sk-1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("密钥无效");
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("ignores Esc while a key is being saved so a failure is still shown", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    const pending = createDeferred<never>();
    vi.spyOn(API, "createCredential").mockReturnValue(pending.promise);
    renderList();

    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "主账号" } });
    fireEvent.change(within(dialog).getByLabelText("密钥"), { target: { value: "sk-1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));
    fireEvent.keyDown(dialog, { key: "Escape" });

    await act(async () => pending.reject(new Error("密钥无效")));
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("密钥无效");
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

  it("shows each masked secret independently in the row", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [KLING_CRED] });
    renderList({ providerId: "kling", secretFields: KLING_SECRET_FIELDS });

    expect(await screen.findByText(/AKfa…5678/)).toBeInTheDocument();
    expect(screen.getByText(/SKse…4321/)).toBeInTheDocument();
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

  it("describes the two groups and marks no single secret field as required", async () => {
    renderKling();
    const dialog = await openAddDialog();

    expect(within(dialog).getByText("密钥 或 Access Key + Secret Key")).toBeInTheDocument();
    for (const label of ["密钥", "Access Key", "Secret Key"]) {
      expect(within(dialog).getByLabelText(label)).not.toBeRequired();
    }
  });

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

  it("sets the key in monospace and leaves the Base URL proportional", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    renderList({ supportsBaseUrl: true });
    const dialog = await openAddDialog();

    expect(within(dialog).getByLabelText("密钥")).toHaveClass("font-mono");
    expect(within(dialog).getByLabelText(BASE_URL_LABEL).closest(".font-mono")).toBeNull();
  });
});

describe("pages/CredentialList connectivity diagnostics, auto-verify and race protection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders structured diagnostics (status badge, operation, latency, message) without available_models", async () => {
    vi.spyOn(API, "listCredentials").mockResolvedValue({
      credentials: [mockCred({ id: 1, name: "主账号", is_active: true })],
    });
    const checkSpy = vi.spyOn(API, "checkProviderConnectivity").mockResolvedValue({
      success: true,
      operation: "list_models",
      latency_ms: 84,
      error_code: null,
      message: "连通正常",
    });

    renderList({ providerId: "openai" });
    fireEvent.click(await screen.findByRole("button", { name: "检查 主账号 连通性" }));

    const status = await screen.findByRole("status", { name: "测试连接" });
    expect(status).toHaveTextContent("连通正常");
    expect(status).toHaveTextContent("只读探针：列出模型");
    expect(status).toHaveTextContent("84 ms");
    expect(status).not.toHaveTextContent("可用模型");
    expect(checkSpy).toHaveBeenCalledWith("openai", 1, { signal: expect.any(AbortSignal) });
  });

  it("auto-verifies newly added inactive key B using B's credential_id and keeps B with warning & retry on failure", async () => {
    const credA = mockCred({ id: 1, provider: "openai", name: "密钥 A", is_active: true });
    const credB = mockCred({ id: 2, provider: "openai", name: "密钥 B", is_active: false });
    vi.spyOn(API, "listCredentials")
      .mockResolvedValueOnce({ credentials: [credA] })
      .mockResolvedValue({ credentials: [credA, credB] });
    vi.spyOn(API, "createCredential").mockResolvedValue(credB);

    const autoDeferred = createDeferred<{
      success: boolean;
      operation: "list_models";
      latency_ms: number;
      error_code: "permission_denied" | null;
      message: string;
    }>();
    const checkSpy = vi
      .spyOn(API, "checkProviderConnectivity")
      .mockReturnValueOnce(autoDeferred.promise)
      .mockResolvedValueOnce({
        success: true,
        operation: "list_models",
        latency_ms: 42,
        error_code: null,
        message: "连通正常",
      });

    renderList({ providerId: "openai" });
    await screen.findByText("密钥 A");

    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "密钥 B" } });
    fireEvent.change(within(dialog).getByLabelText("密钥"), { target: { value: "sk-b" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));

    await vi.waitFor(() => {
      expect(checkSpy).toHaveBeenCalledWith("openai", 2, { signal: expect.any(AbortSignal) });
    });
    expect(screen.getByText("密钥 B")).toBeInTheDocument();
    expect(screen.getByText("自动验证中…")).toBeInTheDocument();

    await act(async () => {
      autoDeferred.resolve({
        success: false,
        operation: "list_models",
        latency_ms: 210,
        error_code: "permission_denied",
        message: "权限不足：当前凭证无权执行「列出模型」只读操作",
      });
    });

    const rowB = screen.getByText("密钥 B").closest("li")!;
    const rowA = screen.getByText("密钥 A").closest("li")!;
    expect(within(rowB).getByText("权限不足")).toBeInTheDocument();
    expect(within(rowB).getByText(/无权执行「列出模型」/)).toBeInTheDocument();
    expect(within(rowB).getByText("210 ms")).toBeInTheDocument();
    expect(within(rowA).getByText("使用中")).toBeInTheDocument();
    expect(within(rowA).queryByRole("status")).not.toBeInTheDocument();

    fireEvent.click(within(rowB).getByRole("button", { name: "重试" }));
    await vi.waitFor(() => expect(within(rowB).getByText("42 ms")).toBeInTheDocument());
    expect(checkSpy).toHaveBeenNthCalledWith(2, "openai", 2, { signal: expect.any(AbortSignal) });
  });

  it("auto-verifies uploaded Vertex JSON credential using the returned credential_id", async () => {
    const vertexCred = mockCred({
      id: 9,
      provider: "gemini-vertex",
      name: "Vertex 凭证",
      api_key_masked: null,
      credentials_filename: "sa.json",
      is_active: true,
    });
    vi.spyOn(API, "listCredentials")
      .mockResolvedValueOnce({ credentials: [] })
      .mockResolvedValue({ credentials: [vertexCred] });
    const upload = vi.spyOn(API, "uploadVertexCredential").mockResolvedValue(vertexCred);
    const user = userEvent.setup();
    const checkSpy = vi.spyOn(API, "checkProviderConnectivity").mockResolvedValue({
      success: true,
      operation: "list_models",
      latency_ms: 95,
      error_code: null,
      message: "连通正常",
    });

    renderList({ providerId: "gemini-vertex", secretFields: [], secretFieldGroups: [] });
    const dialog = await openAddDialog();
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "Vertex 凭证" } });
    await user.click(within(dialog).getByRole("combobox", { name: "计费模式" }));
    await user.click(await screen.findByRole("option", { name: "套餐 / 订阅" }));
    const fileInput = within(dialog).getByLabelText("导入 JSON 凭据文件");
    const jsonFile = new File(['{"project_id":"demo-project"}'], "sa.json", { type: "application/json" });
    fireEvent.change(fileInput, { target: { files: [jsonFile] } });
    fireEvent.click(within(dialog).getByRole("button", { name: "添加密钥" }));

    await vi.waitFor(() => {
      expect(checkSpy).toHaveBeenCalledWith("gemini-vertex", 9, { signal: expect.any(AbortSignal) });
    });
    expect(upload).toHaveBeenCalledWith("Vertex 凭证", jsonFile, "subscription");
    expect(await screen.findByText("95 ms")).toBeInTheDocument();
  });

  it("edits a Vertex credential name and billing mode without requesting a new secret", async () => {
    const user = userEvent.setup();
    const cred = mockCred({ provider: "gemini-vertex", billing_mode: "subscription", credentials_filename: "sa.json" });
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [cred] });
    const update = vi.spyOn(API, "updateCredential").mockResolvedValue();
    renderList({ providerId: "gemini-vertex" });

    const dialog = within(await openEditDialog(cred.name));
    expect(dialog.queryByLabelText("导入 JSON 凭据文件")).not.toBeInTheDocument();
    expect(dialog.queryByLabelText("密钥")).not.toBeInTheDocument();
    expect(dialog.queryByLabelText(BASE_URL_LABEL)).not.toBeInTheDocument();
    fireEvent.change(dialog.getByLabelText("名称"), { target: { value: "Vertex API" } });
    await user.click(dialog.getByRole("combobox", { name: "计费模式" }));
    await user.click(await screen.findByRole("option", { name: "按量付费" }));
    await user.click(dialog.getByRole("button", { name: "保存" }));

    expect(update).toHaveBeenCalledWith("gemini-vertex", cred.id, { name: "Vertex API", billing_mode: "metered" });
  });

  it("discards stale in-flight test responses when a newer test starts or when the credential is edited or deleted", async () => {
    const cred = mockCred({ id: 5, provider: "openai", name: "测试账号", is_active: true });
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [cred] });
    vi.spyOn(API, "updateCredential").mockResolvedValue();
    vi.spyOn(API, "deleteCredential").mockResolvedValue();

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
