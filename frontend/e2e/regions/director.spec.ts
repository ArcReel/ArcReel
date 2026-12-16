import { RECORDED_ACCESS_TOKEN } from "../support/recorded.ts";
import { PROTECTED_CONTRACT_TAG } from "../support/region-triage.ts";
import { expect, test } from "../support/test.ts";
import { RESPONSIVE_TAG } from "../support/viewports.ts";
import { recordedDemoScript, workspaceOverride } from "../support/workspace-override.ts";

const path = "/app/projects/demo/episodes/1";
const project = "/api/v1/projects/demo";
const prompt = "站在钟楼下的两人";
const character = "AlexandraAleksandrovna".repeat(4);

function board(grid = false) {
  return {
    [`GET ${project}/events/stream`]: { status: 404, body: { detail: "页面级套件不回放事件流" } },
    ...workspaceOverride({
      grid_storyboard: grid,
      characters: { [character]: { description: "钟楼看守" } },
    }, {
      scripts: {
        "episode_1.json": {
          ...recordedDemoScript().script,
          segments: [{
            segment_id: "E1S01", duration_seconds: 4, novel_text: "时钟响了。",
            image_prompt: prompt, characters_in_segment: [character],
          }],
        },
      },
    }),
  };
}

test.describe("3D Director", { tag: PROTECTED_CONTRACT_TAG }, () => {
  for (const [lang, title, theme, label] of [
    ["zh", "3D 导演台", "light", "分镜图提示词"],
    ["en", "3D Director", "dark", "Storyboard image prompt"],
    ["vi", "Đạo diễn 3D", "light", "Lời nhắc ảnh phân cảnh"],
    ["ru", "3D-режиссёр", "dark", "Промпт изображения раскадровки"],
  ] as const) {
    test(`${lang} · ${theme} · offline set returns keyboard focus to the shot`, {
      tag: RESPONSIVE_TAG,
    }, async ({ page, api }) => {
      api.override(board());
      await page.addInitScript(({ token, lang, theme }) => {
        localStorage.setItem("arcreel_auth_token", token);
        localStorage.setItem("i18nextLng", lang);
        localStorage.setItem("arcreel_theme", theme);
      }, { token: RECORDED_ACCESS_TOKEN, lang, theme });
      let reads = 0;
      await page.route("**/shots/*/director", async (route) => {
        reads++;
        await route.abort("internetdisconnected");
      });
      await page.goto(path);
      const trigger = page.getByRole("button", { name: title, exact: true });
      await expect(trigger).toBeEnabled();
      expect(await page.locator("html").evaluate((el) => el.classList.contains("dark"))).toBe(theme === "dark");
      expect(reads).toBe(0);
      await trigger.focus();
      await page.keyboard.press("Enter");
      const dialog = page.getByRole("dialog", { name: `${title} · E1S01` });
      await expect(dialog.getByRole("alert")).toBeVisible();
      expect(reads).toBeGreaterThan(0);
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(trigger).toBeFocused();
      await expect(trigger).toBeInViewport();
      await expect(page.getByRole("textbox", { name: label })).toBeEditable();
    });
  }

  test("grid storyboards do not offer a composition", async ({ page, api }) => {
    api.override(board(true));
    await page.addInitScript((token) => localStorage.setItem("arcreel_auth_token", token), RECORDED_ACCESS_TOKEN);
    await page.goto(path);
    await expect(page.getByRole("textbox", { name: "分镜图提示词" })).toHaveValue(prompt);
    await expect(page.getByRole("button", { name: /3D 导演台/ })).toHaveCount(0);
  });
});
