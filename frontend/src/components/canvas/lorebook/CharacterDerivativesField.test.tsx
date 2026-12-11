import { seedTaskState } from "@/test/task-state";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { makeTask, makeWorkspaceResponse } from "@/test/factories";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { Character, CharacterDerivative, ProjectData } from "@/types";
import { AssetGallery } from "./AssetGallery";

const SHEET_PATH = "characters/derivatives/林夕/战斗装.png";

function makeProject(): ProjectData {
  return {
    title: "Demo",
    content_mode: "drama",
    style: "Anime",
    episodes: [],
    characters: {
      林夕: {
        description: "白衣少女",
        character_sheet: "characters/林夕.png",
        derivatives: {
          战斗装: { description: "换上黑色重甲", character_sheet: SHEET_PATH, referenced: true },
          便装: { description: "布衣", referenced: false },
        },
      },
      苏白: { description: "黑衣剑客" },
    },
    scenes: {},
    props: {},
    products: {},
  };
}

let server: ProjectData;

function derivativesOf(name: string): Record<string, CharacterDerivative> {
  const character = server.characters[name] as Character;
  character.derivatives ??= {};
  return character.derivatives;
}

function Harness() {
  const project = useProjectsStore((s) => s.currentProjectData);
  return (
    <AssetGallery
      projectName="demo"
      assetType="character"
      title="角色"
      assets={project?.characters ?? {}}
      readOnly={false}
      onGenerate={vi.fn()}
    />
  );
}

async function openCharacter(user: ReturnType<typeof userEvent.setup>, name = "林夕") {
  render(
    <Router hook={memoryLocation({ path: "/" }).hook}>
      <LeaveGuardProvider>
        <Harness />
      </LeaveGuardProvider>
    </Router>,
  );
  await user.click(screen.getByRole("button", { name }));
  return screen.findByRole("dialog", { name });
}

function rowOf(sheet: HTMLElement, name: string) {
  const heading = within(sheet).getByRole("heading", { name });
  return heading.closest("li") as HTMLElement;
}

describe("角色详情的衍生区块", () => {
  beforeEach(() => {
    server = makeProject();
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: structuredClone(server) });
    vi.spyOn(API, "getWorkspace").mockImplementation(() => Promise.resolve(makeWorkspaceResponse(structuredClone(server))));
    vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({
      assets: [
        { unit_id: "character/林夕", asset_type: "character", name: "林夕", derivative: null, status: "current", description_missing: false, image_to_image: false },
        { unit_id: "character/林夕/战斗装", asset_type: "character", name: "林夕", derivative: "战斗装", status: "current", description_missing: false, image_to_image: false, referenced: true },
        { unit_id: "character/林夕/便装", asset_type: "character", name: "林夕", derivative: "便装", status: "missing", description_missing: false, image_to_image: false, referenced: false },
      ],
    });
    vi.spyOn(API, "getCharacterDerivativeSheets").mockImplementation((_project, character) =>
      Promise.resolve({
        success: true,
        derivatives: Object.fromEntries(
          Object.entries(derivativesOf(character)).map(([name, d]) => [name, { ...d, stale: false }]),
        ),
      }),
    );
    vi.spyOn(API, "updateCharacter").mockImplementation((_p, name, patch) => {
      Object.assign(server.characters[name], patch);
      return Promise.resolve({ success: true });
    });
    vi.spyOn(API, "updateCharacterDerivative").mockImplementation((_p, _c, name, description) => {
      derivativesOf("林夕")[name].description = description;
      return Promise.resolve({ success: true });
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    seedTaskState({ tasks: [], optimisticMarks: new Map() });
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  });

  it("saves both the character and the derivative before switching to the next character", async () => {
    const user = userEvent.setup();
    const sheet = await openCharacter(user);
    await user.type(within(sheet).getByRole("textbox", { name: "描述" }), "，佩剑");
    await user.type(within(rowOf(sheet, "战斗装")).getByRole("textbox", { name: "「战斗装」的外观变化" }), "，披红斗篷");

    await user.click(within(sheet).getByRole("button", { name: "下一个" }));
    const leave = await screen.findByRole("alertdialog");
    await user.click(within(leave).getByRole("button", { name: "保存并切换" }));

    expect(await screen.findByRole("dialog", { name: "苏白" })).toBeInTheDocument();
    expect(API.updateCharacter).toHaveBeenCalledWith("demo", "林夕", { description: "白衣少女，佩剑" });
    expect(API.updateCharacterDerivative).toHaveBeenCalledWith("demo", "林夕", "战斗装", "换上黑色重甲，披红斗篷");
  });

  it.each(["delete", "rename"] as const)("retains an unsaved row after an external %s until it is discarded", async (change) => {
    const user = userEvent.setup();
    const sheet = await openCharacter(user);
    await user.type(within(rowOf(sheet, "战斗装")).getByRole("textbox", { name: "「战斗装」的外观变化" }), "，披红斗篷");
    const table = derivativesOf("林夕");
    if (change === "rename") table.铠甲 = table.战斗装;
    delete table.战斗装;
    await act(() => useProjectsStore.getState().refreshProject("demo"));

    const held = rowOf(sheet, "战斗装");
    expect(within(held).getByRole("textbox", { name: "「战斗装」的外观变化" })).toHaveValue("换上黑色重甲，披红斗篷");
    expect(within(held).getByText("此衍生已被删除或改名。未保存的修改仍保留，保存或放弃后采用当前状态。")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    vi.mocked(API.updateCharacterDerivative).mockRejectedValueOnce(new Error("衍生不存在"));
    await user.click(within(held).getByRole("button", { name: "保存" }));
    expect(await within(held).findByRole("alert")).toHaveTextContent("衍生不存在");
    expect(within(held).getByRole("textbox")).toHaveValue("换上黑色重甲，披红斗篷");

    await user.click(within(held).getByRole("button", { name: "放弃修改" }));
    await waitFor(() => expect(within(sheet).queryByRole("heading", { name: "战斗装" })).not.toBeInTheDocument());
    expect(within(sheet).queryAllByRole("heading", { name: "铠甲" })).toHaveLength(change === "rename" ? 1 : 0);
  });

  it("disables and rechecks derivative rename when an equivalent Unicode task arrives", async () => {
    const user = userEvent.setup();
    const rename = vi.spyOn(API, "renameCharacterDerivative");
    const owner = "Café";
    const derivative = "Gia\u0301p";
    server.characters[owner] = {
      description: "剑客",
      character_sheet: "characters/Café.png",
      derivatives: { [derivative]: { description: "换上铠甲", character_sheet: SHEET_PATH } },
    };
    useProjectsStore.setState({ currentProjectData: structuredClone(server) });
    const sheet = await openCharacter(user, owner);
    await user.click(within(rowOf(sheet, derivative)).getByRole("button", { name: `「${derivative}」的更多操作` }));
    await user.click(await screen.findByRole("menuitem", { name: "重命名衍生" }));
    const input = await within(sheet).findByRole("textbox", { name: `「${derivative}」的新名称` });
    await user.clear(input);
    await user.type(input, "黑甲");
    const form = input.closest("form")!;
    const submit = within(form).getByRole("button", { name: "确认重命名" });
    expect(submit).toBeEnabled();

    act(() => {
      seedTaskState({
        tasks: [makeTask({
          project_name: "demo", task_type: "image_edit", resource_type: "character_derivative",
          resource_id: "Cafe\u0301/Giáp", status: "running",
        })],
      });
      expect(submit).toBeEnabled();
      fireEvent.submit(form);
    });

    expect(submit).toBeDisabled();
    expect(rename).not.toHaveBeenCalled();
    expect(useAppStore.getState().toast?.text).toBe("生成或编辑进行中，暂无法修改衍生");

    expect(within(form.closest("li") as HTMLElement).getByRole("button", { name: "生成中…" })).toBeDisabled();
  });
});
