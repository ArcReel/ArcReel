import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { ProviderModelSelect } from "./ProviderModelSelect";

it("explains subscription aspect ratios and keeps the agent identity on selection", async () => {
  const user = userEvent.setup();
  const onChange = vi.fn();
  const option = "agent-7/gpt-image";
  render(
    <ProviderModelSelect
      aria-label="图像模型"
      value=""
      options={[option]}
      providerNames={{ "agent-7": "Agent · Studio" }}
      modelNames={{ [option]: "GPT Image (Codex)" }}
      onChange={onChange}
    />,
  );
  await user.click(screen.getByLabelText("图像模型"));
  const item = await screen.findByRole("option", { name: /GPT Image/ });
  expect(item).toHaveTextContent("订阅内 · 比例由提示词控制");
  await user.click(item);
  expect(onChange).toHaveBeenCalledWith(option);
});

it("distinguishes an unresolved default from a lack of providers", () => {
  const props = { value: "", options: ["relay/art"], providerNames: {}, onChange: vi.fn(), autoValue: null };
  const { rerender } = render(<ProviderModelSelect {...props} placeholder="请选择图片模型" />);
  const trigger = screen.getByRole("combobox");
  expect(trigger).toHaveTextContent("请选择图片模型");
  rerender(<ProviderModelSelect {...props} allowDefault />);
  expect(trigger).toHaveTextContent("跟随全局默认");
  rerender(<ProviderModelSelect {...props} options={[]} />);
  expect(trigger).toHaveTextContent("自动选择（没有可用的供应商）");
  rerender(<ProviderModelSelect {...props} allowDefault fallbackValue="relay/art" />);
  expect(trigger).toHaveTextContent("跟随全局默认 · relay · art");
});
