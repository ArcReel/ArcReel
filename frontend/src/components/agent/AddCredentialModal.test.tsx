import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";

import { AddCredentialModal } from "./AddCredentialModal";

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("AddCredentialModal", () => {
  it("allows selecting Codex OAuth engine and probes/submits codex engine_kind", async () => {
    const probeSpy = vi.spyOn(API, "probeAgentOAuth").mockImplementation(async (params) => ({
      engine_kind: params?.engine_kind ?? "claude_code",
      cli_installed: true,
      cli_path: `/usr/local/bin/${params?.engine_kind === "codex" ? "codex" : "claude"}`,
      cli_version: "1.0.0",
      logged_in: true,
      auth_method: params?.engine_kind === "codex" ? "chatgpt" : "claude.ai",
      account_ref: `${params?.engine_kind ?? "claude_code"}:acct1`,
      account_label: params?.engine_kind === "codex" ? "codex@example.com" : "claude@example.com",
      plan_tier: "plus",
      state_dir: null,
      limits: [],
      available_models: [],
    }));
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(<AddCredentialModal open onSubmit={onSubmit} onClose={vi.fn()} />);

    fireEvent.click(screen.getByTestId("oauth-engine-codex"));

    await waitFor(() => {
      expect(probeSpy).toHaveBeenCalledWith(
        expect.objectContaining({ engine_kind: "codex" }),
        expect.anything(),
      );
      expect(screen.getByText(/codex@example.com/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_mode: "oauth",
        engine_kind: "codex",
        account_ref: "codex:acct1",
      }),
    );
  });

  it("shows the Codex device code through a translated hint instead of server prose", async () => {
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValue({
      engine_kind: "codex",
      cli_installed: true,
      cli_path: "/usr/local/bin/codex",
      cli_version: "1.0.0",
      logged_in: false,
      auth_method: null,
      account_ref: null,
      account_label: null,
      plan_tier: null,
      state_dir: null,
      limits: [],
      available_models: [],
    });
    vi.spyOn(API, "startAgentOAuthLogin").mockResolvedValue({
      login_id: "login-1",
      engine_kind: "codex",
      mode: "remote_callback",
      status: "pending",
      authorize_url: "https://auth.openai.com/codex/device",
      user_code: "ABCD-1234",
      account_ref: null,
      account_label: null,
      plan_tier: null,
      error: null,
    });
    vi.spyOn(API, "pollAgentOAuthLogin").mockImplementation(() => new Promise(() => {}));

    render(<AddCredentialModal open onSubmit={vi.fn()} onClose={vi.fn()} />);

    fireEvent.click(screen.getByTestId("oauth-engine-codex"));
    fireEvent.click(await screen.findByRole("button", { name: "获取远程授权链接" }));

    expect(await screen.findByText("打开授权链接后输入一次性设备码：ABCD-1234")).toBeInTheDocument();
  });

  it("disables submit before the initial OAuth probe confirms a logged-in account", () => {
    vi.spyOn(API, "probeAgentOAuth").mockImplementation(() => new Promise(() => {}));
    render(<AddCredentialModal open onSubmit={vi.fn()} onClose={vi.fn()} />);

    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
  });
});
