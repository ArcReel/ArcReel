import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { createDeferred } from "@/test/deferred";
import type { ObjectStorageTestResult } from "@/types";


import { MediaStorageSection } from "./MediaStorageSection";
import { validatePublicBaseUrl } from "./PublicBaseUrlBlock";

const CONNECTION = {
  id: 1,
  kind: "s3" as const,
  region: "cn-beijing",
  endpoint: "https://tos-s3-cn-beijing.volces.com",
  bucket: "old-relay",
  addressing_style: "virtual" as const,
  needs_endpoint_review: false,
  access_key_id_masked: "TEST…0001",
  secret_access_key_masked: "tos-…0001",
  updated_at: "2026-11-03T00:00:00Z",
};

const LOCAL_ONLY = {
  connection: null,
  new_image_target: "local" as const,
  pending_ingest_tasks: 0,
};

const EMPTY_PUBLIC_BASE_URL = {
  public_base_url: null,
  active_public_relay_leases: 0,
  supply_mode: "none" as const,
  object_storage_configured: false,
};

const ALL_PASSED_PROBE: ObjectStorageTestResult = {
  success: true,
  steps: [
    { step: "head_bucket", status: "passed" },
    { step: "put_object", status: "passed" },
    { step: "head_object", status: "passed" },
    { step: "presigned_get", status: "passed" },
    { step: "delete_object", status: "passed" },
  ],
  residual_object_key: null,
};

function renderGuarded() {
  const location = memoryLocation({ path: "/", record: true });
  render(
    <Router hook={location.hook}>
      <LeaveGuardProvider>
        <MediaStorageSection />
      </LeaveGuardProvider>
    </Router>,
  );
}

describe("MediaStorageSection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(API, "getObjectStorageConnection").mockResolvedValue(LOCAL_ONLY);
    vi.spyOn(API, "getPublicBaseUrlSettings").mockResolvedValue(EMPTY_PUBLIC_BASE_URL);
  });

  it("首次配置对象存储要求填写密钥，保存后只展示掩码；配置连接不改变新增图片保存位置", async () => {
    vi.spyOn(API, "saveObjectStorageConnection").mockResolvedValue({
      id: 1,
      kind: "s3",
      region: "cn-beijing",
      endpoint: "https://tos-s3-cn-beijing.volces.com",
      bucket: "arcreel-relay",
      addressing_style: "auto",
      needs_endpoint_review: false,
      access_key_id_masked: "TEST…0001",
      secret_access_key_masked: "tos-…0001",
      updated_at: "2026-11-03T00:00:00Z",
      cleanup_failures: {},
    });
    const user = userEvent.setup();
    render(<MediaStorageSection />);

    const targets = await screen.findByRole("radiogroup", { name: "新增图片保存位置" });
    expect(screen.getByText(/项目内所有新增图片.*分镜尾帧、角色原图、商品原图和风格参考图/)).toBeInTheDocument();
    expect(within(targets).getByRole("radio", { name: /^本地/ })).toBeChecked();
    expect(within(targets).getByRole("radio", { name: /^对象存储/ })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("配置对象存储连接后才能选择对象存储")).toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "配置对象存储" }));
    const dialog = await screen.findByRole("dialog", { name: "配置对象存储" });
    expect(within(dialog).getByText(/受管前缀独占提醒/)).toBeInTheDocument();
    expect(within(dialog).getByText(/arcreel-materials\//)).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("区域"), "cn-beijing");
    await user.type(within(dialog).getByLabelText("Endpoint"), "https://tos-s3-cn-beijing.volces.com");
    await user.type(within(dialog).getByLabelText("桶名"), "arcreel-relay");
    const save = within(dialog).getByRole("button", { name: "保存" });
    expect(save).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Access Key ID"), "TEST-TOS-AK-0001");
    await user.type(within(dialog).getByLabelText("Secret Access Key"), "tos-secret-0001");
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      ...LOCAL_ONLY,
      connection: { ...CONNECTION, bucket: "arcreel-relay" },
    });
    await user.click(save);

    expect(API.saveObjectStorageConnection).toHaveBeenCalledWith({
      expected_connection_id: null,
      kind: "s3",
      region: "cn-beijing",
      endpoint: "https://tos-s3-cn-beijing.volces.com",
      bucket: "arcreel-relay",
      addressing_style: "auto",
      access_key_id: "TEST-TOS-AK-0001",
      secret_access_key: "tos-secret-0001",
      delete_remote_objects: undefined,
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText("arcreel-relay")).toBeInTheDocument();
    expect(screen.getByText("TEST…0001")).toBeInTheDocument();
    expect(screen.queryByText("tos-secret-0001")).not.toBeInTheDocument();
    expect(within(targets).getByRole("radio", { name: /^本地/ })).toBeChecked();
    expect(within(targets).getByRole("radio", { name: /^对象存储/ })).not.toHaveAttribute("aria-disabled", "true");
  });

  async function openBucketChange(
    user: ReturnType<typeof userEvent.setup>,
    renderSection: () => void = () => render(<MediaStorageSection />),
  ) {
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({ ...LOCAL_ONLY, connection: CONNECTION });
    const replacement = { ...CONNECTION, id: 2, bucket: "old-relay-2" };
    vi.spyOn(API, "saveObjectStorageConnection").mockImplementation(async () => {
      vi.mocked(API.getObjectStorageConnection).mockResolvedValue({ ...LOCAL_ONLY, connection: replacement });
      return { ...replacement, cleanup_failures: {} };
    });
    renderSection();
    await user.click(await screen.findByRole("button", { name: "编辑对象存储" }));
    const dialog = await screen.findByRole("dialog", { name: "编辑对象存储" });
    await user.type(within(dialog).getByLabelText("桶名"), "-2");
    expect(within(dialog).getByRole("button", { name: "保存" })).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Access Key ID"), "TEST-S3-AK-NEW");
    await user.type(within(dialog).getByLabelText("Secret Access Key"), "TEST-S3-SK-NEW");
    return dialog;
  }

  it("保存冲突后保留编辑内容，并按最新在用对象数进入收敛", async () => {
    const user = userEvent.setup();
    const editor = await openBucketChange(user);
    vi.mocked(API.saveObjectStorageConnection).mockRejectedValueOnce(new ApiRequestError("连接已被引用", undefined, 409));
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      ...LOCAL_ONLY, connection: { ...CONNECTION, in_use_object_count: 1 },
    });
    vi.spyOn(API, "getObjectStorageRelocationPlan").mockResolvedValue(relocationPlan);
    await user.click(within(editor).getByRole("checkbox"));
    await user.click(within(editor).getByRole("button", { name: "保存" }));
    expect(await within(editor).findByText("连接已被引用")).toBeInTheDocument();
    expect(within(editor).getByLabelText("桶名")).toHaveValue("old-relay-2");
    expect(within(editor).getByLabelText("Secret Access Key")).toHaveValue("TEST-S3-SK-NEW");
    await user.click(within(editor).getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alertdialog", { name: "将旧桶在用图片拉回本地并切换连接" })).toBeInTheDocument();
    expect(API.saveObjectStorageConnection).toHaveBeenCalledTimes(1);
  });

  it("离开拦截的保存并离开遇到改桶清理时，先确认，不直接删除", async () => {
    const user = userEvent.setup();
    const dialog = await openBucketChange(user, renderGuarded);

    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "保存并离开" }));

    expect(await screen.findByRole("alertdialog", { name: "保存连接并删除旧桶里的文件？" })).toBeInTheDocument();
    expect(API.saveObjectStorageConnection).not.toHaveBeenCalled();
  });

  it("保存后的连接读取迟到时保留已删除的空态", async () => {
    const stale = createDeferred<Awaited<ReturnType<typeof API.getObjectStorageConnection>>>();
    const settings = { ...LOCAL_ONLY, connection: CONNECTION };
    vi.mocked(API.getObjectStorageConnection)
      .mockResolvedValueOnce(settings).mockResolvedValueOnce(settings)
      .mockReturnValueOnce(stale.promise).mockResolvedValue(settings);
    vi.spyOn(API, "saveObjectStorageConnection").mockResolvedValue({ ...CONNECTION, cleanup_failures: {} });
    vi.spyOn(API, "deleteObjectStorageConnection").mockResolvedValue({ cleanup_failures: {} });
    const user = userEvent.setup();
    render(<MediaStorageSection />);
    await user.click(await screen.findByRole("button", { name: "编辑对象存储" }));
    const editor = await screen.findByRole("dialog");
    await user.type(within(editor).getByLabelText("区域"), "-2");
    await user.click(within(editor).getByRole("button", { name: "保存" }));
    await user.click(await screen.findByRole("button", { name: "删除对象存储连接" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "删除" }));
    await act(async () => stale.resolve(settings));
    expect(screen.getByText("还没有配置对象存储")).toBeInTheDocument();
  });

  it.each([1, 2])("探针补拉先返回时按最新连接 ID %s 复核删除", async (id) => {
    const settings = { ...LOCAL_ONLY, connection: { ...CONNECTION, needs_endpoint_review: true } };
    const clicked = createDeferred<typeof settings>();
    vi.mocked(API.getObjectStorageConnection).mockResolvedValueOnce(settings).mockReturnValueOnce(clicked.promise)
      .mockResolvedValue({ ...settings, connection: { ...CONNECTION, id, needs_endpoint_review: false } });
    const probe = createDeferred<ObjectStorageTestResult>();
    vi.spyOn(API, "checkObjectStorageConnection").mockReturnValue(probe.promise);
    const user = userEvent.setup();
    render(<MediaStorageSection />);
    await user.click(await screen.findByRole("button", { name: "测试连接" }));
    await user.click(screen.getByRole("button", { name: "删除对象存储连接" }));
    await act(async () => probe.resolve(ALL_PASSED_PROBE));
    await act(async () => clicked.resolve(settings));
    expect(Boolean(screen.queryByRole("alertdialog"))).toBe(id === 1);
  });

  it("连接测试在途时替换了连接，旧连接的测试结果不显示在新配置旁", async () => {
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({ ...LOCAL_ONLY, connection: CONNECTION });
    const probe = createDeferred<ObjectStorageTestResult>();
    vi.spyOn(API, "checkObjectStorageConnection").mockReturnValue(probe.promise);
    vi.spyOn(API, "saveObjectStorageConnection").mockResolvedValue({
      ...CONNECTION,
      id: 2,
      bucket: "new-relay",
      cleanup_failures: {},
    });
    const user = userEvent.setup();
    render(<MediaStorageSection />);

    await user.click(await screen.findByRole("button", { name: "测试连接" }));
    await user.click(screen.getByRole("button", { name: "编辑对象存储" }));
    const dialog = await screen.findByRole("dialog", { name: "编辑对象存储" });
    const bucket = within(dialog).getByLabelText("桶名");
    await user.clear(bucket);
    await user.type(bucket, "new-relay");
    await user.type(within(dialog).getByLabelText("Access Key ID"), "TEST-S3-AK-NEW");
    await user.type(within(dialog).getByLabelText("Secret Access Key"), "TEST-S3-SK-NEW");
    await user.click(within(dialog).getByRole("checkbox"));
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      ...LOCAL_ONLY,
      connection: { ...CONNECTION, id: 2, bucket: "new-relay" },
    });
    await user.click(within(dialog).getByRole("button", { name: "保存" }));
    expect(API.saveObjectStorageConnection).toHaveBeenCalledWith(
      expect.objectContaining({ delete_remote_objects: false }),
    );
    expect(await screen.findByText("new-relay")).toBeInTheDocument();

    await act(async () => probe.resolve(ALL_PASSED_PROBE));
    expect(screen.queryByText("ArcReel 实例侧存储测试通过")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "测试连接" })).toBeEnabled();
  });

  it("旧桶存在在用正式对象时，换桶先展示影响摘要弹窗、支持保留旧桶文件并完成收敛切换", async () => {
    vi.mocked(API.getObjectStorageConnection).mockResolvedValueOnce({ ...LOCAL_ONLY, connection: CONNECTION }).mockResolvedValue({
      connection: { ...CONNECTION, in_use_object_count: 4 },
      new_image_target: "object_storage",
      pending_ingest_tasks: 2,
    });
    vi.spyOn(API, "getObjectStorageRelocationPlan").mockResolvedValue({
      connection_id: 1,
      in_use_object_count: 4,
      in_use_reference_count: 5,
      reusable_local_object_count: 1,
      download_object_count: 2,
      estimated_download_bytes: 2 * 1024 * 1024,
      pending_ingest_tasks: 2,
      in_flight_uploads: 0,
      relocating: false,
      relocate_delete_remote: null,
      relocate_mode: null,
      unrecoverable_items: [],
      progress: {
        running: false,
        phase: "idle",
        mode: null,
        delete_remote_objects: true,
        total_objects: 0,
        completed_objects: 0,
        downloaded_objects: 0,
        reused_local_objects: 0,
        total_references: 0,
        promoted_references: 0,
        conflicts_preserved: 0,
        failed_objects: 0,
        last_error_kind: null,
        last_error_message: null,
        unreachable: false,
      },
    });
    const runSpy = vi.spyOn(API, "runObjectStorageRelocation").mockResolvedValue({
      status: "completed",
      mode: "switch",
      delete_remote_objects: false,
      connection: { ...CONNECTION, id: 2, bucket: "next-bucket", in_use_object_count: 0 },
      new_image_target: "object_storage",
      cleanup_failures: {},
      total_objects: 3,
      completed_objects: 3,
      downloaded_objects: 2,
      reused_local_objects: 1,
      total_references: 5,
      promoted_references: 5,
      conflicts_preserved: 1,
      failed_objects: 0,
      error_kind: null,
      error_message: null,
      error_detail: null,
      unreachable: false,
      unrecoverable_items: [],
    });

    const user = userEvent.setup();
    render(<MediaStorageSection />);

    await user.click(await screen.findByRole("button", { name: "编辑对象存储" }));
    const editDialog = await screen.findByRole("dialog", { name: "编辑对象存储" });
    await user.type(within(editDialog).getByLabelText("Endpoint"), "/");
    expect(within(editDialog).getByRole("button", { name: "保存" })).toBeEnabled();
    expect(within(editDialog).queryByRole("checkbox")).not.toBeInTheDocument();
    const bucketInput = within(editDialog).getByLabelText("桶名");
    await user.clear(bucketInput);
    await user.type(bucketInput, "next-bucket");
    await user.type(within(editDialog).getByLabelText("Access Key ID"), "NEW-AK");
    await user.type(within(editDialog).getByLabelText("Secret Access Key"), "NEW-SK");
    await user.click(within(editDialog).getByRole("button", { name: "保存" }));

    const preview = await screen.findByRole("alertdialog");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    const reads = vi.mocked(API.getObjectStorageConnection).mock.calls.length;
    await user.click(within(preview).getByRole("button", { name: "取消" }));
    const restored = await screen.findByRole("dialog", { name: "编辑对象存储" });
    expect(within(restored).getByLabelText("桶名")).toHaveValue("next-bucket");
    expect(within(restored).getByLabelText("Access Key ID")).toHaveValue("NEW-AK");
    expect(within(restored).getByLabelText("Secret Access Key")).toHaveValue("NEW-SK");
    expect(API.getObjectStorageConnection).toHaveBeenCalledTimes(reads);
    await user.click(within(restored).getByRole("button", { name: "保存" }));

    const relocDialog = await screen.findByRole("alertdialog", { name: "将旧桶在用图片拉回本地并切换连接" });
    expect(within(relocDialog).getByText("4 个对象（5 处引用）")).toBeInTheDocument();
    expect(within(relocDialog).getByText("2 个对象，预计 2.0 MB")).toBeInTheDocument();
    expect(within(relocDialog).getByText("1 个对象")).toBeInTheDocument();
    expect(within(relocDialog).getByText(/有 2 个入库任务进行中/)).toBeInTheDocument();

    const keepCheckbox = within(relocDialog).getByRole("checkbox", { name: "保留旧桶文件（不删除旧桶对象）" });
    expect(keepCheckbox).not.toBeChecked();
    await user.click(keepCheckbox);
    expect(keepCheckbox).toBeChecked();

    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      connection: { ...CONNECTION, id: 2, bucket: "next-bucket", in_use_object_count: 0 },
      new_image_target: "object_storage",
      pending_ingest_tasks: 0,
    });
    await user.click(within(relocDialog).getByRole("button", { name: "拉回本地并切换" }));

    expect(runSpy).toHaveBeenCalledWith({
      expected_connection_id: 1,
      mode: "switch",
      delete_remote_objects: false,
      target: expect.objectContaining({
        bucket: "next-bucket",
        access_key_id: "NEW-AK",
        secret_access_key: "NEW-SK",
      }),
    });
    expect(await screen.findByText(/旧桶在用图片已全部拉回本地（共 3 个对象、5 处引用）/)).toBeInTheDocument();
    expect(screen.getByText(/检测到 1 个本地当前文件被外部改写/)).toBeInTheDocument();
    expect(screen.getByText("next-bucket")).toBeInTheDocument();
  });

  const relocationPlan = {
    connection_id: 1,
    in_use_object_count: 2,
    in_use_reference_count: 2,
    reusable_local_object_count: 1,
    download_object_count: 1,
    estimated_download_bytes: 4096,
    pending_ingest_tasks: 0,
    in_flight_uploads: 0,
    relocating: false,
    relocate_delete_remote: null,
    relocate_mode: null,
    unrecoverable_items: [],
    progress: {
      running: false,
      phase: "idle",
      mode: null,
      delete_remote_objects: true,
      total_objects: 0,
      completed_objects: 0,
      downloaded_objects: 0,
      reused_local_objects: 0,
      total_references: 0,
      promoted_references: 0,
      conflicts_preserved: 0,
      failed_objects: 0,
      last_error_kind: null,
      last_error_message: null,
      unreachable: false,
    },
  } satisfies Awaited<ReturnType<typeof API.getObjectStorageRelocationPlan>>;


  it("运行响应丢失后读取锁定状态，重试时清除上一轮进度", async () => {
    vi.mocked(API.getObjectStorageConnection)
      .mockResolvedValueOnce({ ...LOCAL_ONLY, connection: CONNECTION })
      .mockResolvedValue({ ...LOCAL_ONLY, connection: { ...CONNECTION, in_use_object_count: 2 } });
    vi.spyOn(API, "getObjectStorageRelocationPlan").mockResolvedValueOnce(relocationPlan).mockResolvedValue({
      ...relocationPlan, relocating: true, relocate_delete_remote: true,
    });
    const first = createDeferred<Awaited<ReturnType<typeof API.runObjectStorageRelocation>>>();
    const retry = createDeferred<Awaited<ReturnType<typeof API.runObjectStorageRelocation>>>();
    vi.spyOn(API, "runObjectStorageRelocation").mockReturnValueOnce(first.promise).mockReturnValueOnce(retry.promise);
    const status = createDeferred<typeof relocationPlan.progress>();
    const pendingStatus = createDeferred<typeof relocationPlan.progress>();
    const poll = vi.spyOn(API, "getObjectStorageRelocationStatus").mockReturnValueOnce(status.promise)
      .mockReturnValue(pendingStatus.promise);
    const user = userEvent.setup();
    render(<MediaStorageSection />);
    await user.click(await screen.findByRole("button", { name: "删除对象存储连接" }));
    const dialog = within(await screen.findByRole("alertdialog"));
    const start = await dialog.findByRole("button", { name: "拉回本地并删除" });
    vi.useFakeTimers();
    try {
      fireEvent.click(start);
      await act(() => vi.advanceTimersByTimeAsync(900));
      expect(poll).toHaveBeenCalledTimes(1);
      await act(async () => status.resolve({ ...relocationPlan.progress, total_objects: 2, completed_objects: 1 }));
      await act(() => vi.advanceTimersByTimeAsync(299));
      expect(poll).toHaveBeenCalledTimes(1);
      await act(() => vi.advanceTimersByTimeAsync(1));
      expect(poll).toHaveBeenCalledTimes(2);
      expect(dialog.getByText(/已完成 1 \/ 2 个对象/)).toBeInTheDocument();
      await act(async () => first.reject(new Error("响应丢失")));
      expect(poll.mock.calls[1][0]?.signal?.aborted).toBe(true);
      await act(async () => pendingStatus.resolve(relocationPlan.progress));
      await act(() => vi.advanceTimersByTimeAsync(900));
      expect(poll).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
    expect(await dialog.findByRole("button", { name: "取消拉回" })).toBeEnabled();
    expect(dialog.getByRole("checkbox")).toHaveAttribute("aria-disabled", "true");
    await user.click(start);
    expect(start).toBeDisabled();
    expect(dialog.queryByText(/已完成 1 \/ 2 个对象/)).not.toBeInTheDocument();
    await act(async () => retry.reject(new Error("响应丢失")));
  });

  it("页面重载时若连接仍处于收敛中，展示恢复横幅、允许取消收敛且禁止切回对象存储", async () => {
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      connection: {
        ...CONNECTION,
        relocating: true,
        relocate_delete_remote: false,
        relocate_mode: "delete",
        in_use_object_count: 1,
      },
      new_image_target: "local",
      pending_ingest_tasks: 0,
    });
    const cancelSpy = vi.spyOn(API, "cancelObjectStorageRelocation").mockResolvedValue({
      connection: { ...CONNECTION, relocating: false, relocate_delete_remote: null, relocate_mode: null, in_use_object_count: 1 },
      new_image_target: "local",
      pending_ingest_tasks: 0,
    });

    const user = userEvent.setup();
    render(<MediaStorageSection />);

    expect(await screen.findByText("旧桶图片还没有全部拉回本地")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "测试连接" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "继续拉回并删除" })).toBeInTheDocument();
    const targets = screen.getByRole("radiogroup", { name: "新增图片保存位置" });
    expect(within(targets).getByRole("radio", { name: /^对象存储/ })).toHaveAttribute("aria-disabled", "true");

    vi.spyOn(API, "getObjectStorageRelocationPlan").mockResolvedValue({ ...relocationPlan, relocating: true });
    await user.click(screen.getByRole("button", { name: "继续拉回并删除" }));
    const dialog = within(await screen.findByRole("alertdialog"));
    const close = await dialog.findByRole("button", { name: "关闭" });
    await waitFor(() => expect(close).toHaveFocus());
    await user.click(close);
    expect(cancelSpy).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "取消拉回" }));
    expect(cancelSpy).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByText("旧桶图片还没有全部拉回本地")).not.toBeInTheDocument());
  });

  it("无法读取影响清单时禁用强制断开确认", async () => {
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      connection: { ...CONNECTION, relocating: true },
      new_image_target: "local",
      pending_ingest_tasks: 0,
    });
    vi.spyOn(API, "getObjectStorageRelocationPlan").mockRejectedValue(new Error("offline"));
    const user = userEvent.setup();
    render(<MediaStorageSection />);
    await user.click(await screen.findByRole("button", { name: "旧桶不可达？强制断开" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(await within(dialog).findByRole("button", { name: "重试" })).toBeEnabled();
    expect(within(dialog).getByRole("button", { name: "确认强制断开" })).toBeDisabled();
  });

  it("实例公网访问地址校验严格使用 URL 解析，拒绝非法协议、凭证段、查询串与点段", () => {
    expect(validatePublicBaseUrl("")).toEqual({ valid: true, normalized: "" });
    expect(validatePublicBaseUrl("HTTPS://ArcReel.Example.com/app/")).toEqual({
      valid: true,
      normalized: "https://arcreel.example.com/app",
    });
    expect(validatePublicBaseUrl("http://127.0.0.1:1241/")).toEqual({
      valid: true,
      normalized: "http://127.0.0.1:1241",
    });
    for (const invalid of [
      "arcreel.example.com",
      "ftp://arcreel.example.com",
      "https:arcreel.example.com/a/../b",
      "https://user:pass@arcreel.example.com",
      "https://arcreel.example.com?a=1",
      "https://arcreel.example.com#frag",
      "https://arcreel.example.com/a/../b",
    ]) {
      expect(validatePublicBaseUrl(invalid)).toEqual({ valid: false });
    }
  });

  it("实例公网访问地址可达性自测失败时展示摘要与可展开诊断详情", async () => {
    vi.spyOn(API, "testPublicBaseUrl").mockResolvedValue({
      success: false,
      tested_url: "https://arcreel.example.com/api/v1/external-image-relay/ping",
      self_check_only: true,
      error_kind: "redirect_blocked",
      message: "目标地址返回了 HTTP 重定向",
      diagnostic: { code: "HTTP_302", status: 302, message: "" },
    });

    const user = userEvent.setup();
    render(<MediaStorageSection />);
    const region = await screen.findByRole("region", { name: "实例公网访问地址（可选）" });
    await user.type(within(region).getByLabelText("实例公网访问地址"), "https://arcreel.example.com");
    await user.click(within(region).getByRole("button", { name: "测试可达性" }));

    expect(await within(region).findByText("可达性自测未通过")).toBeInTheDocument();
    expect(within(region).getByText("目标地址返回了 HTTP 重定向")).toBeInTheDocument();
    await user.click(within(region).getByRole("button", { name: "详情" }));
    expect(within(region).getByText("HTTP_302: HTTP 302")).toBeInTheDocument();
  });

  it("强制断开缺件清单本地化展示无版本项目图片与已删除项目图片持有方", async () => {
    const activeMediaItem = {
      confirmation_key: "active-media-confirmation",
      holder_kind: "project_media_locator",
      holder_label: "demo / end_frames/scene_1-1.png",
      path: "end_frames/scene_1-1.png",
      digest: "1111111111111111111111111111111111111111111111111111111111111111",
      object_key: "arcreel-materials/sha256/11/1111.png",
      size: 2048,
    };
    const deletedMediaItem = {
      confirmation_key: "deleted-media-confirmation",
      holder_kind: "deleted_project_media_locator",
      holder_label: "demo (20260101T000000Z) / style_reference.png",
      path: "style_reference.png",
      digest: "2222222222222222222222222222222222222222222222222222222222222222",
      object_key: "arcreel-materials/sha256/22/2222.png",
      size: 1024,
    };
    vi.mocked(API.getObjectStorageConnection).mockResolvedValue({
      connection: { ...CONNECTION, in_use_object_count: 2, relocating: true },
      new_image_target: "object_storage",
      pending_ingest_tasks: 0,
    });
    vi.spyOn(API, "getObjectStorageRelocationPlan").mockResolvedValue({
      ...relocationPlan,
      relocating: true,
      unrecoverable_items: [activeMediaItem, deletedMediaItem],
    });

    const user = userEvent.setup();
    render(<MediaStorageSection />);

    await user.click(await screen.findByRole("button", { name: "旧桶不可达？强制断开" }));
    const dialog = await screen.findByRole("alertdialog", { name: "旧桶永久不可达，强制断开连接？" });
    expect(await within(dialog).findByText("项目图片")).toBeInTheDocument();
    expect(within(dialog).getByText("已删除项目图片")).toBeInTheDocument();
    expect(within(dialog).queryByText("project_media_locator")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("deleted_project_media_locator")).not.toBeInTheDocument();
  });
});
