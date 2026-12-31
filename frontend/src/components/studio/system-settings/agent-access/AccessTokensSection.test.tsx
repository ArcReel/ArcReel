import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import type { ApiKeyInfo } from "@/types";

import { ExternalAgentSection } from "./ExternalAgentSection";

const EXISTING: ApiKeyInfo = {
  id: 1,
  name: "外部智能体",
  key_prefix: "arc-live",
  created_at: "2026-01-01T00:00:00Z",
  expires_at: null,
  last_used_at: null,
};

describe("AccessTokensSection", () => {
  beforeEach(() => {
    vi.spyOn(API, "listApiKeys").mockResolvedValue([EXISTING]);
  });

  it("新令牌只填入手动配置，列表只留前缀，隐藏后恢复占位符", async () => {
    vi.mocked(API.listApiKeys).mockResolvedValue([{ ...EXISTING, expires_at: "2020-03-03T00:00:00Z" }]);
    vi.spyOn(API, "createApiKey").mockResolvedValue({
      id: 2,
      name: "CI 流水线",
      key: "arc-new-full-secret",
      key_prefix: "arc-new",
      created_at: "2026-02-01T00:00:00Z",
      expires_at: null,
    });
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    render(<ExternalAgentSection focusTokens={false} />);
    await screen.findByText("arc-live****");
    expect(screen.getByText(/签发的访问令牌（API Key）/)).toBeInTheDocument();

    await user.click(within(screen.getByRole("list")).getByRole("button", { name: "创建访问令牌" }));
    const dialog = await screen.findByRole("dialog", { name: "创建访问令牌" });
    await user.type(within(dialog).getByRole("textbox", { name: "名称" }), "CI 流水线");
    await user.click(within(dialog).getByRole("button", { name: "创建" }));

    await screen.findByRole("dialog", { name: "访问令牌已创建" });
    expect(API.createApiKey).toHaveBeenCalledWith("CI 流水线", 30);
    expect(screen.getByText("arc-new-full-secret")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "复制访问令牌" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("arc-new-full-secret"));

    await user.click(screen.getByRole("button", { name: "完成" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText("arc-new****")).toBeInTheDocument();
    expect(screen.queryByText("arc-new-full-secret")).not.toBeInTheDocument();
    expect(screen.getByText("已有 1 个有效令牌")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "复制提示词" }));
    expect(writeText).toHaveBeenLastCalledWith(`帮我接入 ArcReel。请阅读并执行 ${window.location.origin}/agent-installation-guide.md`);
    await user.click(screen.getByRole("button", { name: "手动配置" }));
    const url = `${window.location.origin}/mcp`;
    const headers = { Authorization: "Bearer arc-new-full-secret" };
    for (const [name, expected] of [
      ["Claude Code", `claude mcp add --transport http arcreel ${url} --header "Authorization: ${headers.Authorization}"`],
      ["Codex", `[mcp_servers.arcreel]\nurl = "${url}"\nhttp_headers = { Authorization = "${headers.Authorization}" }`],
      ["Cursor", { url, headers }],
      ["通用 JSON", { type: "http", url, headers }],
    ] as const) {
      writeText.mockClear();
      await user.click(screen.getByRole("button", { name }));
      await user.click(screen.getByRole("button", { name: "复制 MCP 配置" }));
      expect(writeText).toHaveBeenCalledOnce();
      const [snippet] = writeText.mock.calls[0];
      expect(typeof expected === "string" ? snippet : JSON.parse(snippet).mcpServers.arcreel).toEqual(expected);
    }
    await user.click(screen.getByRole("button", { name: "隐藏令牌" }));
    await user.click(screen.getByRole("button", { name: "复制 MCP 配置" }));
    expect(writeText).toHaveBeenLastCalledWith(expect.stringContaining("Bearer <YOUR_ARC_TOKEN>"));
    expect(API.listApiKeys).toHaveBeenCalledTimes(1);
  });

  it("创建发生在列表加载期间时保留新令牌和既有令牌", async () => {
    const initial = createDeferred<ApiKeyInfo[]>();
    const added: ApiKeyInfo = { ...EXISTING, id: 2, name: "新接入", key_prefix: "arc-new" };
    vi.mocked(API.listApiKeys).mockReturnValueOnce(initial.promise);
    vi.spyOn(API, "createApiKey").mockResolvedValue({ ...added, key: "arc-new-secret" });
    const user = userEvent.setup();
    render(<ExternalAgentSection focusTokens={false} />);
    await user.click(screen.getByRole("button", { name: "创建访问令牌" }));
    const dialog = await screen.findByRole("dialog", { name: "创建访问令牌" });
    await user.type(within(dialog).getByRole("textbox", { name: "名称" }), "新接入");
    await user.click(within(dialog).getByRole("button", { name: "创建" }));
    await screen.findByRole("dialog", { name: "访问令牌已创建" });
    initial.resolve([EXISTING]);
    await user.click(screen.getByRole("button", { name: "完成" }));
    expect(await screen.findByText("arc-new****")).toBeInTheDocument();
    expect(screen.getByText("arc-live****")).toBeInTheDocument();
    vi.spyOn(API, "deleteApiKey").mockResolvedValue(undefined);
    await user.click(screen.getByRole("button", { name: "手动配置" }));
    expect(screen.getByText(/Bearer arc-new-secret/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "吊销「新接入」" }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "吊销" }));
    expect(await screen.findByText(/Bearer <YOUR_ARC_TOKEN>/)).toBeVisible();
    expect(API.listApiKeys).toHaveBeenCalledTimes(1);
  });

  it("吊销失败时对话框保留并显示错误，令牌仍在列表中", async () => {
    vi.spyOn(API, "deleteApiKey").mockRejectedValue(new Error("网络错误"));
    const user = userEvent.setup();
    render(<ExternalAgentSection focusTokens={false} />);
    await screen.findByText("arc-live****");

    await user.click(screen.getByRole("button", { name: "吊销「外部智能体」" }));
    const confirm = await screen.findByRole("alertdialog");
    await user.click(within(confirm).getByRole("button", { name: "吊销" }));

    expect(await within(confirm).findByRole("alert")).toHaveTextContent("网络错误");
    await user.click(within(confirm).getByRole("button", { name: "取消" }));
    await user.click(await screen.findByRole("button", { name: "吊销「外部智能体」" }));
    expect(within(await screen.findByRole("alertdialog")).queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("arc-live****")).toBeInTheDocument();
    expect(API.listApiKeys).toHaveBeenCalledTimes(1);
  });
});
