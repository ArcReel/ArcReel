import { expect, it } from "vitest";

import i18n, { i18nReady } from "@/i18n";
import { toolLabel } from "./work-label";

it.each([
  ["write_project_memory", "写入项目记忆", "notes.md"],
  ["search_user_memory", "检索用户记忆", "光影"],
  ["list_project_memory", "查看项目记忆", ""],
])("历史记忆工具 %s 仍显示本地化名称和摘要", async (id, name, summary) => {
  await i18nReady;
  const input = { filename: "notes.md", query: "光影" };
  expect(toolLabel(`mcp__arcreel__${id}`, input, i18n.t, [])).toMatchObject({ name, summary });
});

it("区分资产写入、造型重命名与不同交付格式", async () => {
  await i18nReady;
  const label = (id: string, input: Record<string, unknown>) =>
    toolLabel(`mcp__arcreel__${id}`, input, i18n.t, []);
  expect(label("upsert_project_assets", { entries: { 小林: {} } })).toMatchObject({
    name: "编辑项目资产",
    summary: "小林",
  });
  expect(label("get_asset_sheet_status", { asset_name: "客厅", type: "scene" }).summary).toBe("客厅");
  expect(label("get_asset_sheet_status", { character_name: "小林" }).summary).toBe("小林");
  expect(label("rename_asset", { table: "scenes", owner_name: "客厅", old_name: "夜景", new_name: "雨夜" }).summary)
    .toBe("客厅 · 夜景 → 雨夜");
  expect(label("rename_asset", { character_name: "小林", old_name: "雨夜", new_name: "冬夜" }).summary)
    .toBe("小林 · 雨夜 → 冬夜");
  expect(label("export_timeline", { format: "final_cut" }).summary).toBe("渲染成片");
  expect(label("export_timeline", { format: "jianying_draft" }).summary).toBe("导出剪映草稿");
});
