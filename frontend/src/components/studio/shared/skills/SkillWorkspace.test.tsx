import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import "@/i18n";
import { ApiRequestError } from "@/api/errors";
import { skillsApi, type ManagedSkill } from "@/api/skills";
import { useAssistantStore } from "@/stores/assistant-store";
import { AgentSettingsView } from "../../system-settings/AgentSettingsView";
import { SkillWorkspace } from "./SkillWorkspace";

const skill: ManagedSkill = {
  name: "dialogue", scope: "global", source_type: "github", source: "org/writers", description: "Dialogue",
  content: "---\nname: dialogue\ndescription: Dialogue\n---\n", path: "dialogue/SKILL.md",
  files: ["SKILL.md", "scripts/run.py"], has_scripts: true, computed_hash: "hash", enabled: true,
  effective: true, global_disabled: false, projection_modified: false,
};

afterEach(() => vi.restoreAllMocks());

it("全局技能页预览脚本和审计结果，只安装勾选的技能", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [] });
  vi.spyOn(skillsApi, "preview").mockResolvedValue({ skills: [
    { ...skill, audit: "high" }, { ...skill, name: "lyrics", has_scripts: false },
  ] });
  const install = vi.spyOn(skillsApi, "install").mockResolvedValue({});
  render(<AgentSettingsView section="agent-skills" />);
  fireEvent.click(await screen.findByText("导入技能"));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByRole("textbox"), { target: { value: "org/writers" } });
  fireEvent.click(dialog.getByText("预览仓库"));
  expect(await dialog.findByText(/高风险/)).toBeInTheDocument();
  expect(dialog.getByText(/含脚本/)).toBeInTheDocument();
  fireEvent.click(dialog.getByRole("checkbox", { name: /dialogue/ }));
  fireEvent.click(dialog.getByText("安装所选技能 (1)"));
  await waitFor(() => expect(install).toHaveBeenCalledWith(undefined, "org/writers", [expect.objectContaining({ name: "dialogue" })], false));
});

it("项目开关只写项目覆盖，已改写的技能须确认后才重置", async () => {
  const local = { ...skill, scope: "builtin" as const, modified: true, projection_modified: true };
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [local] });
  const change = vi.spyOn(skillsApi, "change").mockResolvedValue({});
  const before = useAssistantStore.getState().skillsRevision;
  render(<SkillWorkspace project="demo" />);
  fireEvent.click(await screen.findByRole("switch"));
  expect(change).toHaveBeenCalledWith("demo", { action: "toggle", scope: "builtin", name: "dialogue", enabled: false }, false);
  await waitFor(() => expect(useAssistantStore.getState().skillsRevision).toBeGreaterThan(before));
  change.mockRejectedValueOnce(new ApiRequestError("请确认备份", { confirm_overwrite: true }, 409));
  fireEvent.click(screen.getByText("dialogue"));
  fireEvent.click(screen.getByText("重置项目副本"));
  expect(await screen.findByText("请确认备份")).toBeInTheDocument();
  expect(change).toHaveBeenLastCalledWith("demo", expect.objectContaining({ action: "reset" }), false);
  fireEvent.click(screen.getByText("确认"));
  expect(change).toHaveBeenLastCalledWith("demo", expect.objectContaining({ action: "reset" }), true);
});

it("项目内新建技能默认保存在当前项目", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [] });
  const save = vi.spyOn(skillsApi, "change").mockResolvedValue({});
  render(<SkillWorkspace project="demo" />);
  fireEvent.click(await screen.findByText("新建技能"));
  fireEvent.change(screen.getByLabelText("SKILL.md"), { target: { value: skill.content } });
  fireEvent.click(screen.getByText("保存"));
  expect(save).toHaveBeenCalledWith("demo", expect.objectContaining({ action: "install", scope: "project", content: skill.content }), false);
});
