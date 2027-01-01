import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { BRAND } from "@/branding";
import { LoginPage } from "@/components/studio/auth/LoginPage";
import i18n, { LANGUAGE_DISPLAY_LABELS } from "@/i18n";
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

  it("disables the pending login and restores the action after an inline error", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(Response.json({ detail: "登录失败" }, { status: 401 }));
    const { container } = renderLoginAt("/login");
    submitLogin(container);
    expect(screen.getByRole("button", { name: "登录中…" })).toBeDisabled();
    expect(await screen.findByRole("alert")).toHaveTextContent("登录失败");
    expect(screen.getByRole("button", { name: "登录" })).toBeEnabled();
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

  it("falls back to /app/studio when ?from is an unsafe open-redirect target", async () => {
    const { container, history } = renderLoginAt("/login?from=https%3A%2F%2Fevil.com%2Fapp%2Fx");
    submitLogin(container);
    await waitFor(() => {
      expect(history.at(-1)).toBe("/app/studio");
    });
  });

  it("falls back to /app/studio when no ?from is present", async () => {
    const { container, history } = renderLoginAt("/login");
    submitLogin(container);
    await waitFor(() => {
      expect(history.at(-1)).toBe("/app/studio");
    });
  });
});

describe("LoginPage first-login guidance", () => {
  afterEach(async () => {
    if (i18n.language !== "zh") await i18n.changeLanguage("zh");
  });

  it("switches language without losing entered credentials", async () => {
    const user = userEvent.setup();
    renderLoginAt("/login");
    const selector = screen.getByRole("combobox", { name: "界面语言" });
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(
      Object.values(LANGUAGE_DISPLAY_LABELS),
    );
    await user.type(screen.getByLabelText("用户名"), "alice");
    await user.type(screen.getByLabelText("密码"), "secret");
    for (const lang of ["en", "vi", "ru", "zh"] as const) {
      await user.selectOptions(selector, lang);
      await waitFor(() => expect(selector).toHaveValue(lang));
      expect(screen.getByLabelText(i18n.t("auth:username", { lng: lang }))).toHaveValue("alice");
      expect(screen.getByLabelText(i18n.t("auth:password", { lng: lang }))).toHaveValue("secret");
      expect(screen.getByRole("link")).toHaveAttribute(
        "href",
        `${BRAND.docsUrl}${lang === "zh" ? "" : "/en"}/guide/faq#default-login`,
      );
    }
  });

  it("offers a single docs link explaining where the default credentials come from", () => {
    renderLoginAt("/login");

    const link = screen.getByRole("link", { name: "如何获取默认账号与密码" });
    expect(link).toHaveAttribute("href", `${BRAND.docsUrl}/guide/faq#default-login`);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it.each([
    ["en", "How to find default credentials"],
    ["vi", "Cách lấy tài khoản và mật khẩu mặc định"],
    ["ru", "Как найти логин и пароль по умолчанию"],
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
    expect(screen.getByRole("button", { name: "显示" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "登录" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("link", { name: "如何获取默认账号与密码" })).toHaveFocus();
  });
});

describe("LoginPage controls", () => {
  it("reveals and conceals the password without submitting or duplicating the field label", async () => {
    const user = userEvent.setup();
    renderLoginAt("/login");
    const submit = vi.fn();
    const password = screen.getByLabelText<HTMLInputElement>(/密码/);
    password.form!.addEventListener("submit", submit);
    await user.type(screen.getByLabelText("用户名"), "alice");
    await user.type(password, "secret");
    expect(password).toHaveAttribute("type", "password");

    await user.click(screen.getByRole("button", { name: "显示" }));
    expect(screen.getByLabelText(/密码/)).toHaveAttribute("type", "text");
    await user.click(screen.getByRole("button", { name: "隐藏" }));
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveValue("secret");
    expect(submit).not.toHaveBeenCalled();
  });

  it("switches the active palette and persists the preference", () => {
    const root = document.documentElement;
    const dark = root.classList.contains("dark");
    const stored = localStorage.getItem("arcreel_theme");
    try {
      root.classList.add("dark");
      renderLoginAt("/login");
      const toggle = screen.getByRole("button", { name: "主题" });
      fireEvent.click(toggle);
      expect(root).not.toHaveClass("dark");
      expect(localStorage.getItem("arcreel_theme")).toBe("light");
      fireEvent.click(toggle);
      expect(root).toHaveClass("dark");
    } finally {
      root.classList.toggle("dark", dark);
      if (stored === null) localStorage.removeItem("arcreel_theme");
      else localStorage.setItem("arcreel_theme", stored);
    }
  });

  it("frosts the login card by default", () => {
    renderLoginAt("/login");
    const form = screen.getByLabelText<HTMLInputElement>("用户名").form!;
    expect(form).not.toHaveClass("surface-island");
    expect(form.style.backdropFilter).toContain("blur(");
  });

  it("uses opaque surfaces with reduced transparency", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(prefers-reduced-transparency: reduce)",
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    try {
      renderLoginAt("/login");
      const form = screen.getByLabelText<HTMLInputElement>("用户名").form!;
      for (const surface of [form, screen.getByRole("combobox"), screen.getByRole("button", { name: "主题" })]) {
        expect(surface).toHaveClass("surface-island");
        expect(surface.style.backdropFilter).toBeFalsy();
      }
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([false, true])("chooses both logo variants with reduced motion set to %s", (reduced) => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: reduced && query === "(prefers-reduced-motion: reduce)",
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    try {
      const { container } = renderLoginAt("/login");
      const scene = container.querySelector<HTMLElement>("[style*='animation:']")!;
      expect(scene.style.animation).toContain(reduced ? "none" : "login-drift");
      expect(Array.from(container.querySelectorAll("img"), (img) => img.getAttribute("src"))).toEqual(
        reduced ? ["/logo-light.svg", "/logo.svg"] : ["/logo-animated-light.svg", "/logo-animated.svg"],
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
