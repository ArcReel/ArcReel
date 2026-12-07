import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
