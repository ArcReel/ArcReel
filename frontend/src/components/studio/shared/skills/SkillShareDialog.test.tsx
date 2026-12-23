import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import "@/i18n";
import { ApiRequestError } from "@/api/errors";
import { providersApi } from "@/api/providers";
import { skillsApi, type ManagedSkill } from "@/api/skills";
import { SkillShareDialog } from "./SkillShareDialog";

const skill: ManagedSkill = {
  name: "demo", scope: "global", source_type: "local", description: "Demo", path: "demo/SKILL.md",
  content: "", files: [], has_scripts: false, computed_hash: "hash", enabled: true,
  effective: true, global_disabled: false, projection_modified: false,
};

afterEach(() => vi.restoreAllMocks());

async function openDialog(types: string[], files = ["SKILL.md"], bytes = 1024) {
  vi.spyOn(providersApi, "getSubmissionCapabilities").mockResolvedValue({
    supported_types: types, limits: { skill: { max_files: 1, max_total_bytes: 1024 } },
  });
  vi.spyOn(skillsApi, "checkShare").mockResolvedValue({
    diagnostics: [], digest: "checked", files, total_bytes: bytes,
  });
  render(<SkillShareDialog skill={skill} onClose={vi.fn()} />);
  await screen.findByText("skills/demo/SKILL.md");
}

it("只接受端点的官方服务不显示技能投稿按钮", async () => {
  await openDialog(["endpoint"]);
  expect(screen.queryByText("提交官方市场 PR")).not.toBeInTheDocument();
  expect(screen.getByText("下载投稿 ZIP 包")).toBeEnabled();
});

it.each([
  [400, "invalid_github_username", "GitHub 用户名无效"],
  [422, "submission_too_many_files", "提交的文件过多（最多 1 个）"],
  [422, "submission_too_large", "提交的文件总大小超出上限（1024 字节）"],
] as const)("达到上限仍可投稿，保留 %s %s 的具体原因", async (status, code, message) => {
  vi.spyOn(skillsApi, "submitShare").mockRejectedValue(new ApiRequestError(message, { official_service: { code } }, status));
  await openDialog(["endpoint", "skill"]);
  fireEvent.click(screen.getByText("提交官方市场 PR"));
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.getByText("下载投稿 ZIP 包")).toBeEnabled();
});

it.each([
  { files: ["SKILL.md", "extra.txt"], bytes: 100 },
  { files: ["SKILL.md"], bytes: 1025 },
])("超过官方投稿限制时提示改用 ZIP 并允许下载 $bytes", async ({ files, bytes }) => {
  const download = vi.spyOn(skillsApi, "exportShare").mockResolvedValue();
  await openDialog(["skill"], files, bytes);
  expect(screen.getByText("提交官方市场 PR")).toBeDisabled();
  expect(screen.getByText(/下载投稿 ZIP 包.*手动提交/)).toBeVisible();
  fireEvent.click(screen.getByText("下载投稿 ZIP 包"));
  expect(download).toHaveBeenCalledWith(undefined, "demo", "checked", expect.any(Object));
});
