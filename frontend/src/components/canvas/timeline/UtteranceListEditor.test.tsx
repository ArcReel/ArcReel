import { useState } from "react";
import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { UtteranceListEditor } from "./UtteranceListEditor";
import type { Utterance } from "@/types";


function Harness({ initial }: { initial: Utterance[] }) {
  const [utterances, setUtterances] = useState(initial);
  return <UtteranceListEditor utterances={utterances} onChange={setUtterances} />;
}

describe("UtteranceListEditor", () => {

  it("keeps focus on a later row after an earlier row is removed", () => {
    const rows: Utterance[] = [
      { kind: "voiceover", speaker: null, text: "首行画外音。" },
      { kind: "dialogue", speaker: "阿离", text: "中间台词。" },
      { kind: "voiceover", speaker: null, text: "末行画外音。" },
    ];
    render(<Harness initial={rows} />);

    const lastRow = screen.getByDisplayValue("末行画外音。") as HTMLTextAreaElement;
    lastRow.focus();
    expect(lastRow).toHaveFocus();

    fireEvent.click(screen.getAllByLabelText("删除发声")[0]);

    const stillLast = screen.getByDisplayValue("末行画外音。");
    expect(stillLast).toHaveFocus();
    expect(screen.queryByDisplayValue("首行画外音。")).not.toBeInTheDocument();
  });

  it("keeps a moved row's focus and content bound to the same row", () => {
    const rows: Utterance[] = [
      { kind: "voiceover", speaker: null, text: "首行画外音。" },
      { kind: "dialogue", speaker: "阿离", text: "中间台词。" },
      { kind: "voiceover", speaker: null, text: "末行画外音。" },
    ];
    render(<Harness initial={rows} />);

    const lastRow = screen.getByDisplayValue("末行画外音。") as HTMLTextAreaElement;
    lastRow.focus();

    fireEvent.click(screen.getAllByLabelText("上移")[2]);

    const focused = document.activeElement as HTMLTextAreaElement;
    expect(focused.value).toBe("末行画外音。");
  });
});
