import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";

import { AddCredentialModal } from "./AddCredentialModal";

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("AddCredentialModal", () => {

  it("disables submit before the initial OAuth probe confirms a logged-in account", () => {
    vi.spyOn(API, "probeAgentOAuth").mockImplementation(() => new Promise(() => {}));
    render(<AddCredentialModal open onSubmit={vi.fn()} onClose={vi.fn()} />);

    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
  });
});
