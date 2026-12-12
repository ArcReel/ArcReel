import { useState } from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { DialogueListEditor } from "./DialogueListEditor";
import type { DialogueUtterance } from "@/types";

const dialogue: DialogueUtterance[] = [
  { kind: "dialogue", speaker: "韩青", text: "好险的关隘！田单未能攻破，正面尚未被攻破？" },
];

describe("DialogueListEditor", () => {

  it("lets IME use Enter to commit a candidate", () => {
    render(<DialogueListEditor dialogue={dialogue} onChange={() => {}} />);
    const prevented = !fireEvent.keyDown(screen.getByDisplayValue(dialogue[0].text), {
      key: "Enter",
      isComposing: true,
    });
    expect(prevented).toBe(false);
  });

  it("keeps each remaining row's own DOM node and content after removing a middle row", () => {
    function Wrapper() {
      const [items, setItems] = useState<DialogueUtterance[]>([
        { kind: "dialogue", speaker: "甲", text: "第一行" },
        { kind: "dialogue", speaker: "乙", text: "第二行" },
        { kind: "dialogue", speaker: "丙", text: "第三行" },
      ]);
      return <DialogueListEditor dialogue={items} onChange={setItems} />;
    }
    render(<Wrapper />);

    const firstLineNode = screen.getByDisplayValue("第一行");
    const thirdLineNode = screen.getByDisplayValue("第三行");

    const removeButtons = screen.getAllByRole("button", { name: "删除对话" });
    fireEvent.click(removeButtons[1]);

    expect(screen.getByDisplayValue("第一行")).toBe(firstLineNode);
    expect(screen.getByDisplayValue("第三行")).toBe(thirdLineNode);
    expect(screen.queryByDisplayValue("第二行")).not.toBeInTheDocument();
    expect(screen.getByDisplayValue("甲")).toBeInTheDocument();
    expect(screen.getByDisplayValue("丙")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("乙")).not.toBeInTheDocument();
  });
});
