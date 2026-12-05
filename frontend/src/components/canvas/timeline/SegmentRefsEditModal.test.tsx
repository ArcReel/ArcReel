import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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
  it("does not render when open=false", () => {
    const { container } = render(
      <SegmentRefsEditModal {...baseProps} open={false} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders dialog with three sections (character/scene/prop)", () => {
    render(<SegmentRefsEditModal {...baseProps} />);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("角色")).toBeInTheDocument();
    expect(screen.getByText("场景")).toBeInTheDocument();
    expect(screen.getByText("道具")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Hero/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Villain/ })).toBeInTheDocument();
  });

  it("clicking a row toggles selection without calling onSave (batch mode)", () => {
    const onSave = vi.fn();
    render(<SegmentRefsEditModal {...baseProps} onSave={onSave} />);

    const villainRow = screen.getByRole("button", { name: /Villain/ });
    expect(villainRow).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(villainRow);
    expect(villainRow).toHaveAttribute("aria-pressed", "true");
    expect(onSave).not.toHaveBeenCalled();
  });

  it("apply button is disabled until at least one change is made", () => {
    render(<SegmentRefsEditModal {...baseProps} />);
    const saveBtn = screen.getByRole("button", { name: "确定" });
    expect(saveBtn).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: /Villain/ }));
    expect(saveBtn).toBeEnabled();
  });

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

  it("cancel does not call onSave and triggers onClose", () => {
    const onSave = vi.fn();
    const onClose = vi.fn();
    render(
      <SegmentRefsEditModal {...baseProps} onSave={onSave} onClose={onClose} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Villain/ }));
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(onSave).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it("renders stale references that exist in initial props but not in dictionaries", () => {
    render(
      <SegmentRefsEditModal
        {...baseProps}
        initialCharacters={["Hero", "Ghost"]}
      />,
    );
    const ghostRow = screen.getByRole("button", { name: /Ghost/ });
    expect(ghostRow).toBeInTheDocument();
    expect(ghostRow).toHaveAccessibleName(expect.stringContaining("失效"));
    fireEvent.click(ghostRow);
    expect(screen.getByRole("button", { name: "确定" })).toBeEnabled();
  });

  it("empty dictionary shows manage link button (kind passed to callback)", () => {
    const onManageClick = vi.fn();
    render(
      <SegmentRefsEditModal
        {...baseProps}
        characters={{}}
        initialCharacters={[]}
        onManageClick={onManageClick}
      />,
    );
    const manageLinks = screen.getAllByRole("button", { name: /前往管理/ });
    expect(manageLinks.length).toBeGreaterThan(0);
    fireEvent.click(manageLinks[0]);
    expect(onManageClick).toHaveBeenCalledWith("character");
  });

  it("search filters rows by name (case-insensitive)", () => {
    render(<SegmentRefsEditModal {...baseProps} />);
    const search = screen.getByPlaceholderText("搜索…");
    fireEvent.change(search, { target: { value: "vil" } });
    expect(screen.getByRole("button", { name: /Villain/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Mentor/ })).not.toBeInTheDocument();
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

  it("does not mark an already-registered derivative as an unresolved reference", () => {
    const withDerivative: Record<string, Character> = {
      Hero: { description: "main protagonist", derivatives: { Armored: { description: "in black armor" } } },
    };
    render(
      <SegmentRefsEditModal
        {...baseProps}
        characters={withDerivative}
        initialCharacters={["Hero/Armored"]}
      />,
    );

    expect(screen.queryByText("此引用已失效，点击可移除")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Hero \/ Armored/ })).toHaveAttribute("aria-pressed", "true");
  });

  it("close (X) button invokes onClose", () => {
    const onClose = vi.fn();
    render(<SegmentRefsEditModal {...baseProps} onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("opens fullscreen original image when clicking a row thumbnail without toggling selection or nesting buttons", async () => {
    const user = userEvent.setup();
    const withSheets: Record<string, Character> = {
      Hero: { description: "main protagonist", character_sheet: "characters/Hero.png" },
      Villain: { description: "antagonist" },
    };
    render(
      <SegmentRefsEditModal
        {...baseProps}
        characters={withSheets}
        initialCharacters={[]}
      />,
    );

    const editDialog = screen.getByRole("dialog", { name: "编辑引用" });
    expect(editDialog.querySelector("button button")).toBeNull();
    expect(screen.queryByRole("button", { name: "查看「Villain」的大图" })).not.toBeInTheDocument();

    const heroToggle = within(editDialog).getByRole("button", { name: /^Hero/ });
    expect(heroToggle).toHaveAttribute("aria-pressed", "false");

    await user.click(within(editDialog).getByRole("button", { name: "查看「Hero」的大图" }));
    const viewer = await screen.findByRole("dialog", { name: "Hero" });
    expect(within(viewer).getByRole("img", { name: "Hero" })).toHaveAttribute(
      "src",
      "/api/v1/files/demo/characters/Hero.png",
    );
    expect(heroToggle).toHaveAttribute("aria-pressed", "false");

    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "编辑引用" })).toBeInTheDocument();

    const villainToggle = within(editDialog).getByRole("button", { name: /^Villain/ });
    expect(villainToggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(within(villainToggle).getByText("V"));
    expect(villainToggle).toHaveAttribute("aria-pressed", "true");
  });
});
