import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAppStore } from "@/stores/app-store";
import { API } from "@/api";
import type { McpServerItem } from "@/types";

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
    expect(screen.getByRole("status", { name: "加载中…" })).toHaveAttribute("aria-busy", "true");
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

it("keeps the stored OAuth mode on edit without offering a relay selector", async () => {
  const row = { ...sampleServer, oauth: { ...sampleServer.oauth, enabled: true, relay_mode: "reverse_relay" as const } };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [row], effective: [] });
  const patch = vi.spyOn(API, "updateMcpServer").mockResolvedValue(row);
  render(<McpServersSection />);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  expect(screen.getByLabelText("客户端 ID")).toBeVisible();
  expect(screen.queryByText("OAuth 中继模式")).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("显示名称"), { target: { value: "Docs" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(patch).toHaveBeenCalledWith(row.id, expect.objectContaining({
    oauth: expect.objectContaining({ relay_mode: "reverse_relay" }),
  }));
});

it("keeps the 100th environment variable when adding a new one", async () => {
  const env = Object.fromEntries(Array.from({ length: 100 }, (_, index) => [`KEY_${index}`, "value"]));
  const row = { ...sampleServer, transport: "stdio" as const, command: "sample", env };
  vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [row], effective: [] });
  const patch = vi.spyOn(API, "updateMcpServer").mockResolvedValue(row);
  render(<McpServersSection />);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.click(screen.getByRole("button", { name: "新增条目" }));
  fireEvent.change(screen.getAllByLabelText("键名")[100], { target: { value: "NEW" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(patch).toHaveBeenCalledWith(row.id, expect.objectContaining({ env: { ...env, NEW: "" } }));
});
