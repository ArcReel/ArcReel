import { render, screen } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { TextTierFields, type TextTierValue } from "./TextTierFields";

const EMPTY: TextTierValue = { default: "", simple: "", complex: "" };
const OPTIONS = ["gemini/g25", "ark/qwen"];
const PROVIDER_NAMES = { gemini: "Gemini", ark: "Ark" };

async function expandTiers(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByText("按用途指定模型"));
}

describe("TextTierFields", () => {
  it("keeps the default model dropdown resident and collapses the two tiers behind 按用途指定模型", async () => {
    const user = userEvent.setup();
    render(
      <TextTierFields
        value={EMPTY}
        onChange={() => {}}
        options={OPTIONS}
        providerNames={PROVIDER_NAMES}
        defaultLabel="自动选择"
      />,
    );
    expect(screen.getByRole("combobox", { name: "默认模型" })).toBeInTheDocument();
    expect(screen.getByText(/智能体接入/)).toBeInTheDocument();

    await expandTiers(user);
    expect(screen.getByRole("combobox", { name: "简单任务" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "复杂任务" })).toBeInTheDocument();
    expect(screen.getByText(/图像输入/)).toBeInTheDocument();
    expect(screen.getByText(/脚本生成/)).toBeInTheDocument();
  });

  it("shows the resolved fallback value inside each empty tier (project-priority chain)", async () => {
    const user = userEvent.setup();
    render(
      <TextTierFields
        value={EMPTY}
        onChange={() => {}}
        options={OPTIONS}
        providerNames={PROVIDER_NAMES}
        defaultLabel="使用全局默认"
        fallbacks={{ default: "gemini/g25", simple: "gemini/g25", complex: "gemini/g25" }}
      />,
    );
    expect(screen.getByRole("combobox", { name: "默认模型" })).toHaveTextContent(
      /跟随全局默认 · Gemini · g25/,
    );

    await expandTiers(user);
    for (const name of ["简单任务", "复杂任务"]) {
      expect(screen.getByRole("combobox", { name })).toHaveTextContent(/跟随默认 · Gemini · g25/);
    }
  });

  it("auto-expands the tier section when a tier is already set", () => {
    render(
      <TextTierFields
        value={{ ...EMPTY, complex: "ark/qwen" }}
        onChange={() => {}}
        options={OPTIONS}
        providerNames={PROVIDER_NAMES}
        defaultLabel="使用全局默认"
      />,
    );
    expect(screen.getByRole("combobox", { name: "复杂任务" })).toHaveTextContent(/qwen/);
    expect(screen.getByText("已指定 1 项")).toBeInTheDocument();
  });

  it("renders only the default model when showTiers is false (creation wizard)", () => {
    render(
      <TextTierFields
        value={EMPTY}
        onChange={() => {}}
        options={OPTIONS}
        providerNames={PROVIDER_NAMES}
        defaultLabel="使用全局默认"
        showTiers={false}
      />,
    );
    expect(screen.getAllByRole("combobox")).toHaveLength(1);
    expect(screen.queryByText("按用途指定模型")).not.toBeInTheDocument();
  });

  it.each([
    ["ark-coding-plan/model", true],
    ["gemini/g25", false],
  ] as const)("checks hidden tiers against the inherited simple model %s", (simple, expectedRisk) => {
    render(
      <TextTierFields
        value={EMPTY}
        onChange={() => {}}
        options={OPTIONS}
        providerNames={PROVIDER_NAMES}
        defaultLabel="使用全局默认"
        fallbacks={{ default: "ark/qwen", simple, complex: "ark/qwen" }}
        planRiskProviders={new Set(["ark-coding-plan"])}
        showTiers={false}
      />,
    );
    expect(screen.queryByRole("note") !== null).toBe(expectedRisk);
  });

  it("calls onChange writing only the edited tier key", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <TextTierFields
        value={EMPTY}
        onChange={onChange}
        options={OPTIONS}
        providerNames={PROVIDER_NAMES}
        defaultLabel="自动选择"
      />,
    );
    await expandTiers(user);
    await user.click(screen.getByRole("combobox", { name: "简单任务" }));
    await screen.findByRole("listbox");
    await user.click(screen.getByRole("option", { name: /g25/ }));
    expect(onChange).toHaveBeenCalledWith({ default: "", simple: "gemini/g25", complex: "" });
  });

  it("shows a restrained non-blocking risk hint when an effective text model belongs to a plan channel", () => {
    const planRiskProviders = new Set(["ark-coding-plan"]);
    const { rerender } = render(
      <TextTierFields
        value={{ ...EMPTY, default: "ark/qwen" }}
        onChange={() => {}}
        options={[...OPTIONS, "ark-coding-plan/deepseek-v3.2"]}
        providerNames={{ ...PROVIDER_NAMES, "ark-coding-plan": "火山方舟 Coding Plan" }}
        defaultLabel="自动选择"
        planRiskProviders={planRiskProviders}
      />,
    );
    expect(screen.queryByRole("note")).not.toBeInTheDocument();

    rerender(
      <TextTierFields
        value={{ ...EMPTY, default: "ark-coding-plan/deepseek-v3.2" }}
        onChange={() => {}}
        options={[...OPTIONS, "ark-coding-plan/deepseek-v3.2"]}
        providerNames={{ ...PROVIDER_NAMES, "ark-coding-plan": "火山方舟 Coding Plan" }}
        defaultLabel="自动选择"
        planRiskProviders={planRiskProviders}
      />,
    );
    expect(screen.getByRole("note")).toHaveTextContent(/套餐通道/);
  });
});
