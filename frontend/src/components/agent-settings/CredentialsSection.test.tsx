import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";

import { CredentialsSection } from "./CredentialsSection";

beforeEach(() => {
  vi.spyOn(API, "listAgentConnections").mockResolvedValue({ connections: [] });
  vi.spyOn(API, "probeAgentOAuth").mockResolvedValue({
    engine_kind: "claude_code",
    cli_installed: true,
    cli_path: "/usr/local/bin/claude",
    cli_version: "2.1.0",
    logged_in: false,
    auth_method: null,
    account_ref: null,
    account_label: null,
    plan_tier: null,
    state_dir: null,
    limits: [],
    available_models: [],
  });
  vi.spyOn(API, "listAcpRegistry").mockResolvedValue({ entries: [] });
});

describe("CredentialsSection", () => {
  it("reopens the add dialog without the previous draft input", async () => {
    render(<CredentialsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "添加接入" }));
    fireEvent.click(await screen.findByTestId("auth-mode-local-acp"));
    fireEvent.change(screen.getByTestId("acp-command-input"), { target: { value: "/usr/local/bin/my-acp" } });

    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "添加接入" }));
    await screen.findByRole("dialog");
    expect(screen.getByTestId("auth-mode-oauth")).toHaveAttribute("aria-pressed", "true");
  });
});
