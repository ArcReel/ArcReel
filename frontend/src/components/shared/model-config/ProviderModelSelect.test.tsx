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
