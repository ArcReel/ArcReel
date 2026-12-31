import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "@/i18n";
import { NarrationVoiceInput } from "./NarrationVoiceInput";

const VOICES = [
  { id: "bb_narrator_warm", label: "温润男旁白 · standard · zh" },
  { id: "bb_heroine_calm", label: "冷静女声 · standard · zh" },
];

function ControlledVoiceInput({ onChange }: { onChange: (v: string) => void }) {
  const [val, setVal] = useState("bb_narrator_warm");
  return (
    <div>
      <label htmlFor="v">旁白音色</label>
      <NarrationVoiceInput
        id="v"
        value={val}
        onChange={(next) => {
          setVal(next);
          onChange(next);
        }}
        voices={VOICES}
      />
    </div>
  );
}

describe("NarrationVoiceInput", () => {
  it("displays readable voice label and allows picking from searchable dropdown or entering custom ID when open", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<ControlledVoiceInput onChange={onChange} />);

    const trigger = screen.getByRole("combobox", { name: "旁白音色" });
    expect(trigger).toHaveTextContent("温润男旁白 · standard · zh");

    await user.click(trigger);
    await user.click(await screen.findByText("冷静女声 · standard · zh"));
    expect(onChange).toHaveBeenCalledWith("bb_heroine_calm");
    expect(trigger).toHaveTextContent("冷静女声 · standard · zh");

    await user.click(trigger);
    const search = await screen.findByPlaceholderText("搜索音色名称或 ID");
    await user.type(search, "my_custom_clone");
    await user.click(await screen.findByText("使用自定义音色 ID「my_custom_clone」"));
    expect(onChange).toHaveBeenCalledWith("my_custom_clone");
    expect(trigger).toHaveTextContent("my_custom_clone");
  });

  it("hides custom ID creation when closedVoices is true", async () => {
    const user = userEvent.setup();
    render(
      <div>
        <label htmlFor="v">旁白音色</label>
        <NarrationVoiceInput id="v" value="bb_narrator_warm" onChange={vi.fn()} voices={VOICES} closedVoices />
      </div>,
    );

    await user.click(screen.getByRole("combobox", { name: "旁白音色" }));
    const search = await screen.findByPlaceholderText("搜索音色名称或 ID");
    await user.type(search, "not_in_list");
    expect(screen.queryByText(/使用自定义音色 ID/)).not.toBeInTheDocument();
    expect(screen.getByText("没有匹配的音色")).toBeInTheDocument();
  });
});
