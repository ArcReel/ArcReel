import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import type { McpServerItem } from "@/types";

import { AgentCliSection } from "./AgentCliSection";
import { McpServersSection } from "./McpServersSection";

const sampleServer: McpServerItem = {
  id: 1,
  scope: "instance",
  scope_id: "",
  name: "context7",
  display_name: "Context7 Docs",
  transport: "http",
  enabled: true,
  override_mode: "define",
  command: null,
  args: [],
  cwd: null,
  env: {},
  secret_env_keys: [],
  url: "https://mcp.context7.com/mcp",
  headers: {},
  secret_header_keys: ["Authorization"],
  oauth: {
    enabled: false,
    relay_mode: "direct",
    client_id: null,
    has_client_secret: false,
    authorization_url: null,
    token_url: null,
    scopes: [],
  },
  source: "manual",
  needs_secrets: false,
  missing_secret_keys: [],
  created_at: null,
  updated_at: null,
};

beforeEach(() => {
  vi.restoreAllMocks();
  useAppStore.setState({toast:null});
});

describe("McpServersSection", () => {
  it("lists MCP services without plaintext secrets and supports read-only CLI import", async () => {
    vi.spyOn(API, "listMcpServers").mockResolvedValue({
      servers: [sampleServer],
      effective: [],
    });
    vi.spyOn(API, "discoverLocalMcpServers").mockResolvedValue({
      discovered: [
        {
          source_cli: "codex",
          source_path: "/Users/demo/.codex/config.toml",
          name: "node_repl",
          transport: "stdio",
          command: "npx",
          args: ["-y", "node-repl"],
          cwd: null,
          env: {},
          url: null,
          headers: {},
          stripped_secret_keys: ["GITHUB_TOKEN"],
          oauth_enabled: false,
          oauth_client_id: null,
          already_configured: false,
        },
      ],
    });
    const importSpy = vi.spyOn(API, "importLocalMcpServers").mockResolvedValue({
      imported: [{ ...sampleServer, id: 2, name: "node_repl", display_name: null, transport: "stdio" }],
      skipped: [],
    });

    render(<McpServersSection />);
    expect(await screen.findByText("Context7 Docs")).toBeInTheDocument();
    expect(screen.getByText(/1 项加密密钥/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "从本机 CLI 导入" }));
    expect(await screen.findByText("node_repl")).toBeInTheDocument();
    expect(screen.getByText(/GITHUB_TOKEN/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /导入所选/ }));
    await waitFor(() =>
      expect(importSpy).toHaveBeenCalledWith({
        scope: "instance",
        scope_id: "",
        items: [{ source_cli: "codex", name: "node_repl" }],
      }),
    );
  });
});

describe("AgentCliSection", () => {
  it("renders detected CLI statuses, resolution sources, and managed install action", async () => {
    vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({
      engines: [
        {
          engine_kind: "claude_code",
          display_name: "Claude Code",
          installed: true,
          resolved_path: "/Users/demo/.local/bin/claude",
          real_path: "/Users/demo/.local/share/claude/versions/2.1.337",
          resolved_source: "path",
          explicit_path: null,
          version: "2.1.337 (Claude Code)",
          install_channel: "native_updater",
          update_policy: "controlled_channel",
          supports_managed_distribution: true,
          managed_version: null,
          managed_versions: [],
          active_lease_count: 1,
          update_command: ["/Users/demo/.local/bin/claude", "update"],
          manual_install_hint: "curl -fsSL https://claude.ai/install.sh | bash",
          active_job: null,
        },
      ],
    });

    render(<AgentCliSection />);
    expect(await screen.findByText("Claude Code")).toBeInTheDocument();
    expect(screen.getByText("系统 PATH")).toBeInTheDocument();
    expect(screen.getByText("原生安装器")).toBeInTheDocument();
    expect(screen.getByText(/1 个活跃会话租约/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "安装托管版本" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "检查并更新" })).toBeInTheDocument();
  });
});

it("edits the local definition of an inherited name", async () => {
  const local = { ...sampleServer, scope: "project" as const, scope_id: "demo" };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({
    servers: [local],
    effective: [{ ...local, effective_scope: "project", inherited_from_scope: "instance", source_server_id: 1 }],
  });
  render(<McpServersSection scope="project" scopeId="demo" />);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  expect(screen.getByLabelText("显示名称")).toHaveValue("Context7 Docs");
});

it("resets a project toggle after its instance definition was removed", async () => {
  const local = { ...sampleServer, scope: "project" as const, scope_id: "demo", override_mode: "toggle" as const };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [local], effective: [] });
  const remove = vi.spyOn(API, "deleteMcpServer").mockResolvedValue(undefined);
  render(<McpServersSection scope="project" scopeId="demo" />);
  fireEvent.click(await screen.findByRole("button", { name: "恢复继承" }));
  expect(remove).toHaveBeenCalledWith(local.id);
});

it("preserves original argument boundaries when saving a display name", async () => {
  const local = {
    ...sampleServer,
    transport: "stdio" as const,
    command: "sample",
    args: ["", " padded ", "with\nnewline"],
  };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [local], effective: [] });
  const patch = vi.spyOn(API, "updateMcpServer").mockResolvedValue(local);
  render(<McpServersSection />);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByLabelText("显示名称"), { target: { value: "Changed" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(patch).toHaveBeenCalledWith(local.id, expect.objectContaining({ args: local.args }));
});

it("guards unsaved edits when leaving the dialog", async () => {
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [sampleServer], effective: [] });
  render(
    <LeaveGuardProvider>
      <McpServersSection />
    </LeaveGuardProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByLabelText("显示名称"), { target: { value: "Draft" } });
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(await screen.findByText("有未保存的修改")).toBeInTheDocument();
});

it("keeps both service rows busy during overlapping writes", async () => {
  vi.spyOn(API, "listMcpServers").mockResolvedValue({
    servers: [sampleServer, { ...sampleServer, id: 2, name: "other" }],
    effective: [],
  });
  const first = createDeferred<typeof sampleServer>();
  const second = createDeferred<typeof sampleServer>();
  vi.spyOn(API, "updateMcpServer").mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  render(<McpServersSection />);
  const [a, b] = await screen.findAllByRole("switch");
  fireEvent.click(a);
  fireEvent.click(b);
  expect(screen.getAllByRole("button", { name: "编辑" })[0]).toBeDisabled();
  first.resolve(sampleServer);
  await waitFor(() => expect(screen.getAllByRole("button", { name: "编辑" })[0]).toBeEnabled());
  expect(screen.getAllByRole("button", { name: "编辑" })[1]).toBeDisabled();
  second.resolve(sampleServer);
});

it("shows only the refresh error after a saved edit", async () => {
  vi.spyOn(API, "listMcpServers")
    .mockResolvedValueOnce({ servers: [sampleServer], effective: [] })
    .mockRejectedValue(new Error("refresh failed"));
  vi.spyOn(API, "updateMcpServer").mockResolvedValue(sampleServer);
  render(<McpServersSection />);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(await screen.findByText(/refresh failed/)).toBeInTheDocument();
  expect(useAppStore.getState().toast?.tone).not.toBe("success");
});

it("retries only the refresh after an import succeeded", async () => {
  vi.spyOn(API, "listMcpServers")
    .mockResolvedValueOnce({ servers: [], effective: [] })
    .mockRejectedValueOnce(new Error("refresh failed"))
    .mockResolvedValue({ servers: [sampleServer], effective: [] });
  vi.spyOn(API, "discoverLocalMcpServers").mockResolvedValue({
    discovered: [
      {
        ...sampleServer,
        source_cli: "codex",
        source_path: "config.toml",
        stripped_secret_keys: [],
        oauth_enabled: false,
        oauth_client_id: null,
        already_configured: false,
      },
    ],
  });
  const post = vi.spyOn(API, "importLocalMcpServers").mockResolvedValue({ imported: [sampleServer], skipped: [] });
  render(<McpServersSection />);
  fireEvent.click(screen.getByRole("button", { name: "从本机 CLI 导入" }));
  await screen.findByRole("checkbox");
  fireEvent.click(screen.getByRole("button", { name: /导入所选/ }));
  expect(await screen.findByRole("button", { name: "重试" })).toBeInTheDocument();
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  expect(useAppStore.getState().toast?.tone).not.toBe("success");
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(post).toHaveBeenCalledTimes(1);
});

it("puts the variable length deletion description in a keyboard scroll region", async () => {
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [sampleServer], effective: [] });
  render(<McpServersSection />);
  fireEvent.click(await screen.findByRole("button", { name: "删除" }));
  const region = screen.getByRole("region", { name: "删除 MCP 服务" });
  expect(region).toHaveAttribute("tabindex", "0");
  expect(region).toHaveTextContent("Context7 Docs");
});

it("fills query secrets and independent HTTP headers into their own fields", async () => {
  const row = {
    ...sampleServer,
    url: "https://docs.invalid?apiKey=${API_KEY}&tag=${TOKEN}",
    needs_secrets: true,
    missing_secret_keys: ["API_KEY", "TOKEN"],
    missing_launch_secret_keys: ["API_KEY"],
  };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [row], effective: [] });
  const patch = vi.spyOn(API, "updateMcpServer").mockResolvedValue(row);
  render(<McpServersSection />);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  for (const key of row.missing_secret_keys) {
    const input = screen.getByDisplayValue(key);
    const value = input.parentElement!.querySelector('input[type="password"]')!;
    fireEvent.change(value, { target: { value: key + "-value" } });
  }
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(patch).toHaveBeenCalledWith(
    row.id,
    expect.objectContaining({
      secret_env: { API_KEY: "API_KEY-value" },
      secret_headers: { TOKEN: "TOKEN-value" },
    }),
  );
});

it.each(["instance", "project"] as const)("makes clipped %s names keyboard accessible", async (scope) => {
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(400);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(100);
  const row = { ...sampleServer, scope, name: "a".repeat(64), display_name: "b".repeat(128) };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({
    servers: [row],
    effective: [{ ...row, effective_scope: scope, inherited_from_scope: null, source_server_id: row.id }],
  });
  render(<McpServersSection scope={scope} scopeId={scope === "project" ? "demo" : ""} />);
  expect(await screen.findByText(row.name)).toHaveAttribute("tabindex", "0");
  expect(screen.getByText(row.display_name)).toHaveAttribute("tabindex", "0");
});
