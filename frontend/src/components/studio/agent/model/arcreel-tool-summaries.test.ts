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
