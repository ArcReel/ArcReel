import type { Page } from "@playwright/test";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect, type ApiOverrides } from "../support/test.ts";


const PATH = "/app/settings?section=arcreel-agent";

const MANY_AGENT_CONNECTIONS: ApiOverrides = {
  "GET /api/v1/agent/connections": {
    status: 200,
    body: {
      connections: Array.from({ length: 8 }, (_, i) => ({
        id: i + 1,
        auth_mode: i % 2 === 0 ? "oauth" : "local_acp",
        billing_mode: "subscription",
        engine_kind: i % 2 === 0 ? "claude_code" : "acp",
        preset_id: i % 2 === 0 ? null : "acp-custom",
        display_name: `智能体直连 ${i + 1} · 华东二区备用订阅账号（仅限内部项目使用）`,
        account_ref: i % 2 === 0 ? `acct-${i + 1}` : null,
        account_label: i % 2 === 0 ? `team-${i + 1}@example.com` : null,
        plan_tier: i % 2 === 0 ? "Max" : null,
        cli_path: i % 2 === 0 ? null : `/usr/local/bin/custom-acp-${i + 1}`,
        cli_args: i % 2 === 0 ? null : ["--stdio"],
        state_dir: null,
        model: i % 2 === 0 ? "claude-sonnet-4-6" : null,
        is_active: i === 0,
        created_at: "2026-09-01T00:00:00Z",
      })),
    },
  },
};

async function sectionReady(page: Page) {
  await page.getByRole("heading", { name: "智能体接入" }).waitFor();
}

defineRegionScenarios("全局设置 · ArcReel Agent", [
  {
    name: "没有智能体接入时，本分区就地提示内嵌 Agent 未配置",
    a11y: true,
    path: PATH,
    ready: async (page) => {
      await sectionReady(page);
      await page.getByText("ArcReel Agent 尚未配置").waitFor();
      await page.getByText(/还没有智能体接入/).waitFor();
    },
  },
  {
    name: "智能体接入多且名称长时展开高级运行参数，修改后外壳底行的保存按钮可见可用",
    path: PATH,
    api: MANY_AGENT_CONNECTIONS,
    ready: async (page) => {
      await sectionReady(page);
      await page.getByRole("listitem", { name: /直连 8 ·/ }).waitFor();
    },
    act: async (page) => {
      await page.getByRole("button", { name: "高级", exact: true }).click();
      const field = page.getByRole("spinbutton", { name: "最大并发会话数" });
      await expect(field).toBeEnabled();
      await field.fill("8");
      const main = page.getByRole("main");
      await main.evaluate((el) => el.scrollTo({ top: el.scrollHeight }));
      await expect(main.getByRole("link", { name: "提示词模板" })).toBeInViewport();
      await expect(page.getByRole("button", { name: "保存", exact: true })).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("button", { name: "保存", exact: true })).toBeEnabled();
    },
  },
  {
    name: "添加智能体接入对话框切换到本地 ACP 后，内容可滚动到底，底部按钮始终可见",
    viewports: "both",
    a11y: true,
    path: PATH,
    api: {
      "GET /api/v1/agent/acp/registry": {
        status: 200,
        body: { entries: [] },
      },
    },
    ready: sectionReady,
    act: async (page) => {
      await page.getByRole("button", { name: "添加接入" }).click();
      const dialog = page.getByRole("dialog", { name: "添加接入" });
      await dialog.getByTestId("auth-mode-local-acp").click();
      await expect(dialog.getByTestId("acp-command-input")).toBeVisible();
      const last = dialog.getByLabel("默认模型");
      await last.scrollIntoViewIfNeeded();
      await expect(last).toBeInViewport({ ratio: 1 });
      await expect(dialog.getByRole("button", { name: "取消" })).toBeInViewport({ ratio: 1 });
      await expect(dialog.getByRole("button", { name: "添加", exact: true })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "删除智能体接入前弹出确认，说明删除的对象",
    path: PATH,
    api: MANY_AGENT_CONNECTIONS,
    ready: async (page) => {
      await sectionReady(page);
      await page.getByRole("listitem", { name: /直连 2 ·/ }).waitFor();
    },
    act: async (page) => {
      await page.getByRole("listitem", { name: /直连 2 ·/ }).getByRole("button", { name: "删除" }).click();
      const dialog = page.getByRole("alertdialog", { name: "删除智能体接入" });
      await expect(dialog).toContainText("智能体直连 2");
      await expect(dialog.getByRole("button", { name: "删除接入" })).toBeVisible();
      await expect(dialog.getByRole("button", { name: "取消" })).toBeFocused();
    },
  },
], { spec: "settings-arcreel-agent.spec.ts" });
