import { providersApi } from "@/api/providers";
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
  files: [{ path: "SKILL.md", size: 42, sha256: "aa" }, { path: "scripts/run.py", size: 9, sha256: "bb", content: "print(42)" }], has_scripts: true, computed_hash: "hash", enabled: true,
  effective: true, global_disabled: false, projection_modified: false,
};

afterEach(() => vi.restoreAllMocks());

it("技能列表加载失败后取消导入，仍可重试加载", async () => {
  vi.spyOn(skillsApi, "list").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ skills: [skill] });
  render(<SkillWorkspace />);
  expect(await screen.findByRole("alert")).toHaveTextContent("offline");
  fireEvent.click(screen.getByText("导入技能"));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "关闭" }));
  fireEvent.click(await screen.findByRole("button", { name: "重试" }));
  expect(await screen.findByText("dialogue")).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("全局技能页预览脚本，只安装勾选的技能", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [] });
  vi.spyOn(skillsApi, "preview").mockResolvedValue({ skills: [
    skill, { ...skill, name: "lyrics", has_scripts: false },
  ] });
  const install = vi.spyOn(skillsApi, "install").mockResolvedValue({});
  render(<AgentSettingsView section="agent-skills" />);
  fireEvent.click(await screen.findByText("导入技能"));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByRole("textbox"), { target: { value: "org/writers" } });
  fireEvent.click(dialog.getByText("预览仓库"));
  expect(await dialog.findByText(/含脚本/)).toBeInTheDocument();
  expect(dialog.queryByText(/安全审计/)).not.toBeInTheDocument();
  fireEvent.click(dialog.getAllByRole("button", { name: "scripts/run.py" })[0]);
  expect(dialog.getByText("print(42)")).toBeVisible();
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

it("技能图标与编辑器双向同步，保存时保留说明和正文", async () => {
  const content = skill.content.replace("name:", "icon: mic # voice\nname:") + "icon: example";
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [{ ...skill, content, title: "对白", icon: "mic" }] });
  const save = vi.spyOn(skillsApi, "change").mockResolvedValue({});
  render(<SkillWorkspace />);
  fireEvent.click(await screen.findByRole("button", { name: /对白.*\/dialogue/ }));
  const editor = screen.getByRole("textbox", { name: "SKILL.md" });
  fireEvent.click(screen.getByRole("button", { name: /技能图标.*mic/ }));
  fireEvent.click(await screen.findByRole("button", { name: "camera" }));
  expect(editor).toHaveValue(content.replace("mic", "camera"));
  const edited = content.replace("mic", "film");
  fireEvent.change(editor, { target: { value: edited } });
  expect(screen.getByRole("button", { name: /技能图标.*film/ })).toBeVisible();
  fireEvent.click(screen.getByText("保存"));
  expect(save).toHaveBeenCalledWith(undefined, expect.objectContaining({ action: "edit", content: edited }), false);
});

it("项目内新建技能默认保存在当前项目", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [] });
  const save = vi.spyOn(skillsApi, "change").mockResolvedValue({});
  render(<SkillWorkspace project="demo" />);
  fireEvent.click(await screen.findByText("新建技能"));
  fireEvent.change(screen.getByLabelText("SKILL.md"), { target: { value: skill.content } });
  fireEvent.click(screen.getByRole("button", { name: /技能图标/ }));
  fireEvent.click(await screen.findByRole("button", { name: "film" }));
  expect(screen.getByLabelText("SKILL.md")).toHaveValue(skill.content.replace("\n---\n", "\nicon: film\n---\n"));
  fireEvent.click(screen.getByRole("button", { name: /技能图标/ }));
  fireEvent.click(await screen.findByRole("button", { name: "自动分配" }));
  fireEvent.click(screen.getByText("保存"));
  expect(save).toHaveBeenCalledWith("demo", expect.objectContaining({ action: "install", scope: "project", content: skill.content }), false);
});

it.each([undefined, "demo"])("自建技能通过预检后可离线下载投稿 ZIP 包 %s", async (project) => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [
    { ...skill, scope: project ? "project" : "global", source_type: "local" },
  ] });
  vi.spyOn(providersApi, "getSubmissionCapabilities").mockResolvedValue(project
    ? { supported_types: [], limits: {} }
    : { supported_types: ["endpoint"], limits: { skill: { max_files: 1, max_total_bytes: 1024 } } });
  const check = vi.spyOn(skillsApi, "checkShare").mockResolvedValue({
    diagnostics: [], digest: "checked", files: ["SKILL.md"],
  });
  const download = vi.spyOn(skillsApi, "exportShare").mockResolvedValue();
  render(<SkillWorkspace project={project} />);
  fireEvent.click(await screen.findByText("dialogue"));
  fireEvent.click(screen.getByText("分享到市场"));
  expect(await screen.findByText("skills/dialogue/SKILL.md")).toBeVisible();
  expect(check).toHaveBeenCalledWith(project, "dialogue", expect.objectContaining({ title: "dialogue", description: "Dialogue" }), expect.any(AbortSignal));
  expect(screen.queryByText("提交官方市场 PR")).not.toBeInTheDocument();
  const exportButton = screen.getByText("下载投稿 ZIP 包");
  expect(exportButton).toBeEnabled();
  fireEvent.click(exportButton);
  expect(download).toHaveBeenCalledWith(project, "dialogue", "checked", expect.any(Object));
});

it("预检显示凭证所在文件并阻止投稿与导出", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [{ ...skill, source_type: "local" }] });
  vi.spyOn(providersApi, "getSubmissionCapabilities").mockResolvedValue({
    supported_types: ["skill"], limits: { skill: { max_files: 64, max_total_bytes: 3145728 } },
  });
  vi.spyOn(skillsApi, "checkShare").mockResolvedValue({
    diagnostics: [{ file: "scripts/run.py", path: "$", code: "val_market_skill_secret", message: "明文凭证" }],
  });
  render(<SkillWorkspace />);
  fireEvent.click(await screen.findByText("dialogue"));
  fireEvent.click(screen.getByText("分享到市场"));
  expect(await screen.findByRole("alert")).toHaveTextContent(/scripts\/run.py.*明文凭证/);
  expect(screen.getByText("提交官方市场 PR")).toBeDisabled();
  expect(screen.getByText("下载投稿 ZIP 包")).toBeDisabled();
});


it("本地化拖放导入只接受两种技能扩展名", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [] });
  const preview = vi.spyOn(skillsApi, "preview").mockResolvedValue({ skills: [skill] });
  render(<SkillWorkspace />);
  fireEvent.click(await screen.findByText("导入技能"));
  const drop = screen.getByRole("button", { name: /选择 .zip/ });
  expect(screen.getByLabelText(/选择 .zip/)).toHaveClass("sr-only");
  fireEvent.drop(drop, { dataTransfer: { files: [new File([], "bad.txt")] } });
  expect(await screen.findByRole("alert")).toHaveTextContent(".skill");
  expect(preview).not.toHaveBeenCalled();
  const file = new File([], "writer.skill");
  fireEvent.drop(drop, { dataTransfer: { files: [file] } });
  expect(await screen.findByText("writer.skill")).toBeVisible();
  expect(preview).toHaveBeenCalledWith(file);
});

it("项目技能可查看脚本、拦截含凭证的导出并复制到全局", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [{ ...skill, scope: "project" }] });
  vi.spyOn(skillsApi, "download").mockRejectedValue(new ApiRequestError("scripts/run.py 中疑似含有明文凭证", {}, 422));
  const change = vi.spyOn(skillsApi, "change").mockResolvedValue({});
  render(<SkillWorkspace project="demo" />);
  fireEvent.click(await screen.findByText("dialogue"));
  fireEvent.click(screen.getByRole("button", { name: "scripts/run.py" }));
  expect(screen.getByText("print(42)")).toBeVisible();
  fireEvent.click(screen.getByText("导出 ZIP"));
  expect(await screen.findByRole("alert")).toHaveTextContent(/明文凭证/);
  fireEvent.click(screen.getByText("复制到全局"));
  expect(change).toHaveBeenCalledWith("demo", { action: "promote", name: "dialogue", scope: "project" }, false);
});

it("内置技能可复制为当前工作区的新技能", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [{ ...skill, scope: "builtin" }] });
  const change = vi.spyOn(skillsApi, "change").mockResolvedValue({});
  render(<SkillWorkspace project="demo" />);
  fireEvent.click(await screen.findByText("dialogue"));
  fireEvent.click(screen.getByRole("button", { name: "复制为新技能" }));
  fireEvent.change(screen.getByDisplayValue("dialogue-copy"), { target: { value: "writer" } });
  fireEvent.change(screen.getByLabelText("展示名称"), { target: { value: "Writer" } });
  fireEvent.click(screen.getByRole("button", { name: "复制为新技能" }));
  expect(change).toHaveBeenCalledWith("demo", { action: "fork", name: "dialogue", scope: "builtin", new_name: "writer", title: "Writer" }, false);
});

it("官方服务不接受技能时仍能下载同一份预检后的投稿包", async () => {
  vi.spyOn(skillsApi, "list").mockResolvedValue({ skills: [{ ...skill, source_type: "local", author: "Alex" }] });
  vi.spyOn(providersApi, "getSubmissionCapabilities").mockResolvedValue({
    supported_types: ["skill"], limits: { skill: { max_files: 64, max_total_bytes: 3145728 } },
  });
  vi.spyOn(skillsApi, "checkShare").mockResolvedValue({ diagnostics: [], digest: "checked" });
  const download = vi.spyOn(skillsApi, "exportShare").mockResolvedValue();
  const submit = vi.spyOn(skillsApi, "submitShare").mockRejectedValue(new ApiRequestError(
    "unsupported", { official_service: { code: "submission_type_unsupported" } }, 422,
  ));
  render(<SkillWorkspace />);
  fireEvent.click(await screen.findByText("dialogue"));
  fireEvent.click(screen.getByText("分享到市场"));
  fireEvent.change(screen.getByLabelText("一句话简介"), { target: { value: "Updated" } });
  await waitFor(() => expect(screen.getByText("提交官方市场 PR")).toBeEnabled());
  fireEvent.click(screen.getByText("提交官方市场 PR"));
  expect(await screen.findByRole("alert")).toHaveTextContent(/手动提交/);
  expect(submit).toHaveBeenCalledWith(undefined, "dialogue", "checked", expect.objectContaining({ author: "Alex", description: "Updated" }));
  expect(screen.getByText("下载投稿 ZIP 包")).toBeEnabled();
  fireEvent.click(screen.getByText("下载投稿 ZIP 包"));
  expect(download).toHaveBeenCalledWith(undefined, "dialogue", "checked", expect.objectContaining({ author: "Alex", description: "Updated" }));
});
