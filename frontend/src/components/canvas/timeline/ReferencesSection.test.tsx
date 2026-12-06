import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReferencesSection } from "./ReferencesSection";
import { useProjectsStore } from "@/stores/projects-store";
import type { ProjectData } from "@/types";


const PROJECT = {
  title: "p",
  content_mode: "drama",
  style: "",
  episodes: [],
  characters: {
    阿岚: {
      description: "本体",
      character_sheet: "characters/阿岚.png",
      derivatives: { 战斗装: { description: "重甲", character_sheet: "characters/derivatives/阿岚/战斗装.png" } },
    },
  },
  scenes: {},
  props: {},
} as unknown as ProjectData;

beforeEach(() => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: PROJECT });
});

function renderSection(characterNames: string[]) {
  return render(
    <ReferencesSection
      projectName="demo"
      contentMode="drama"
      characterNames={characterNames}
      sceneNames={[]}
      propNames={[]}
      onSave={vi.fn()}
    />,
  );
}

describe("ReferencesSection", () => {
  it("shows the derivative's own sheet in the avatar stack", () => {
    renderSection(["阿岚", "阿岚/战斗装"]);

    const sources = screen.getAllByRole("img").map((img) => img.getAttribute("src") ?? "");
    expect(sources.some((src) => src.includes("characters/阿岚.png"))).toBe(true);
    expect(sources.some((src) => src.includes("characters/derivatives/阿岚/战斗装.png"))).toBe(true);
  });

  it("does not count a registered derivative as an unregistered reference", () => {
    renderSection(["阿岚/战斗装"]);

    expect(screen.queryByText(/项失效/)).not.toBeInTheDocument();
  });

  it("still counts a derivative the character does not have", async () => {
    renderSection(["阿岚/夜行衣"]);

    fireEvent.click(screen.getByRole("button", { name: "1 项失效" }));
    expect(await screen.findByRole("dialog")).toHaveAccessibleDescription("此引用已失效，点击可移除");
  });

  it("opens fullscreen original image when clicking a RefThumbnail without opening the edit modal, and has no nested buttons", async () => {
    const user = userEvent.setup();
    const { container } = renderSection(["阿岚", "阿岚/战斗装"]);

    expect(container.querySelector("button button")).toBeNull();

    await user.click(screen.getByRole("button", { name: "查看「阿岚」的大图" }));
    const viewer = await screen.findByRole("dialog", { name: "阿岚" });
    expect(within(viewer).getByRole("img", { name: "阿岚" })).toHaveAttribute(
      "src",
      "/api/v1/files/demo/characters/阿岚.png",
    );
    expect(screen.queryByRole("dialog", { name: "编辑引用" })).not.toBeInTheDocument();

    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "编辑引用" }));
    expect(await screen.findByRole("dialog", { name: "编辑引用" })).toBeInTheDocument();
  });
});
