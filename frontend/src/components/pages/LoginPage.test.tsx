import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { BRAND } from "@/branding";
import { LoginPage } from "@/components/pages/LoginPage";
import i18n from "@/i18n";
import { useAuthStore } from "@/stores/auth-store";

function renderLoginAt(path: string) {
  const memory = memoryLocation({ path, record: true });
  const view = render(
    <Router hook={memory.hook}>
      <LoginPage />
    </Router>,
  );
  return { ...view, history: memory.history };
}

function submitLogin(container: HTMLElement) {
  fireEvent.change(container.querySelector<HTMLInputElement>("#login-username")!, {
    target: { value: "alice" },
  });
  fireEvent.change(container.querySelector<HTMLInputElement>("#login-password")!, {
    target: { value: "pw" },
  });
  fireEvent.submit(container.querySelector("form")!);
}

describe("LoginPage returnTo consumption", () => {
  beforeEach(() => {
    useAuthStore.setState({
      token: null,
      username: null,
      isAuthenticated: false,
      isLoading: false,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue({ access_token: "tok-123" }),
      } as unknown as Response),
    );
  });

  it("navigates to a valid internal ?from path after successful login", async () => {
    const { container, history } = renderLoginAt("/login?from=%2Fapp%2Fprojects%2Fdemo%3Ftab%3Dscene");
    submitLogin(container);
    await waitFor(() => {
      expect(history.at(-1)).toBe("/app/projects/demo?tab=scene");
    });
  });

  it("preserves the URL hash in the return path", async () => {
    const { container, history } = renderLoginAt("/login?from=%2Fapp%2Fprojects%2Fdemo%23shot-3");
    submitLogin(container);
    await waitFor(() => {
      expect(history.at(-1)).toBe("/app/projects/demo#shot-3");
    });
  });

  it("falls back to /app/projects when ?from is an unsafe open-redirect target", async () => {
    const { container, history } = renderLoginAt("/login?from=https%3A%2F%2Fevil.com%2Fapp%2Fx");
    submitLogin(container);
    await waitFor(() => {
      expect(history.at(-1)).toBe("/app/projects");
    });
  });

  it("falls back to /app/projects when no ?from is present", async () => {
    const { container, history } = renderLoginAt("/login");
    submitLogin(container);
    await waitFor(() => {
      expect(history.at(-1)).toBe("/app/projects");
    });
  });
});

describe("LoginPage first-login guidance", () => {
  afterEach(async () => {
    if (i18n.language !== "zh") await i18n.changeLanguage("zh");
  });

  it("tells self-hosted users where the first-login credentials live without asking them to register", () => {
    renderLoginAt("/login");

    const hint = screen.getByText(/首次登录无需注册/);
    expect(hint).toHaveTextContent("admin");
    expect(hint).toHaveTextContent(".env");
    expect(hint).toHaveTextContent("AUTH_PASSWORD");

    const link = screen.getByRole("link", { name: "首次登录说明" });
    expect(link).toHaveAttribute("href", `${BRAND.docsUrl}/guide/faq#default-login`);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it.each([
    ["en", "First sign-in help"],
    ["vi", "Hướng dẫn đăng nhập lần đầu"],
    ["ru", "Справка по первому входу"],
  ] as const)("links the %s UI to the English FAQ entry", async (lang, label) => {
    await i18n.changeLanguage(lang);
    renderLoginAt("/login");

    expect(screen.getByRole("link", { name: label })).toHaveAttribute(
      "href",
      `${BRAND.docsUrl}/en/guide/faq#default-login`,
    );
  });

  it("keeps the username field focused first and reaches the docs link after the submit button", async () => {
    const user = userEvent.setup();
    renderLoginAt("/login");

    expect(screen.getByLabelText("用户名")).toHaveFocus();
    await user.tab();
    expect(screen.getByLabelText("密码")).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "登录" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("link", { name: "首次登录说明" })).toHaveFocus();
  });
});
