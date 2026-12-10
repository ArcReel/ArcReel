import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SegmentRefsEditModal } from "./SegmentRefsEditModal";
import type { Character, Prop, Scene } from "@/types";

const characters: Record<string, Character> = {
  Hero: { description: "main protagonist" },
  Villain: { description: "antagonist" },
  Mentor: { description: "guide" },
};
const scenes: Record<string, Scene> = {
  Forest: { description: "deep woods" },
};
const props: Record<string, Prop> = {
  Sword: { description: "legendary blade" },
};

const baseProps = {
  open: true,
  onClose: () => {},
  onSave: () => {},
  initialCharacters: ["Hero"],
  initialScenes: [],
  initialProps: [],
  characters,
  scenes,
  props,
  projectName: "demo",
};

describe("SegmentRefsEditModal", () => {

  it("applying calls onSave with only changed fields", () => {
    const onSave = vi.fn();
    render(<SegmentRefsEditModal {...baseProps} onSave={onSave} />);

    fireEvent.click(screen.getByRole("button", { name: /Villain/ }));
    fireEvent.click(screen.getByRole("button", { name: /Forest/ }));

    fireEvent.click(screen.getByRole("button", { name: "确定" }));
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][0]).toEqual({
      characters: ["Hero", "Villain"],
      scenes: ["Forest"],
    });
  });

  it("lists each character form and toggles the raw `本体/衍生` reference", () => {
    const withDerivative: Record<string, Character> = {
      Hero: {
        description: "main protagonist",
        derivatives: { Armored: { description: "in black armor" } },
      },
    };
    const onSave = vi.fn();
    render(
      <SegmentRefsEditModal
        {...baseProps}
        characters={withDerivative}
        initialCharacters={[]}
        onSave={onSave}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Hero \/ Armored/ }));
    fireEvent.click(screen.getByRole("button", { name: "确定" }));

    expect(onSave).toHaveBeenCalledWith({ characters: ["Hero/Armored"] });
  });
});
