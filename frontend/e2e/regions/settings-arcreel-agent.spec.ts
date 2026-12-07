import type { Page } from "@playwright/test";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect, type ApiOverrides } from "../support/test.ts";


const PATH = "/app/settings?section=arcreel-agent";

function tierStatus(
  tier: string,
  model_name: string,
  entry_display_name: string | null,
  manually_bound = false,
  binding_stale = false,
) {
  return { tier, model_name, entry_display_name, manually_bound, binding_stale, priced: entry_display_name !== null };
}

const MANY_AGENT_CONNECTIONS: ApiOverrides = {
  "GET /api/v1/agent/connections": {
    status: 200,
    body: {
      connections: Array.from({ length: 8 }, (_, i) => ({
        id: i + 1,
        auth_mode: "api_key",
        billing_mode: "metered",
        protocol: "anthropic",
        engine_kind: "claude_code",
        engine_override: false,
        preset_id: "__custom__",
        display_name: `自建 Anthropic 兼容网关 ${i + 1} · 华东二区备用线路（按量计费，仅限内部项目使用）`,
        icon_key: null,
        base_url: `https://anthropic-gateway-${i + 1}.internal.example.com/v1/proxy/claude-compatible/messages-endpoint`,
        api_key_masked: "sk-ant-****…a1b2",
        account_ref: null,
        account_label: null,
        plan_tier: null,
        cli_path: null,
        state_dir: null,
        model: "claude-sonnet-4-5-20250929-extended-context-preview",
        haiku_model: "claude-haiku-4-5-20251001",
        sonnet_model: "claude-sonnet-4-5-20250929",
        opus_model: "claude-opus-4-1-20250805",
        subagent_model: "claude-haiku-4-5-20251001",
        multiplier: 0.85,
        tiers: [
          tierStatus("model", "claude-sonnet-4-5-20250929-extended-context-preview", null),
          tierStatus("haiku", "claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
          tierStatus("sonnet", "claude-sonnet-4-5-20250929", "Claude Sonnet 4.5", true),
          tierStatus("opus", "claude-opus-4-1-20250805", null, false, true),
          tierStatus("subagent", "claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
        ],
        is_active: i === 0,
        created_at: "2026-09-01T00:00:00Z",
      })),
    },
  },
};

const OAUTH_PROBE_NOT_INSTALLED: ApiOverrides = {
  "GET /api/v1/agent/protocols": {
    status: 200,
    body: {
      protocols: [{
        protocol: "anthropic",
        default_engine_kind: "claude_code",
        supported_engine_kinds: ["claude_code"],
        available_engine_kinds: ["claude_code"],
        supports_presets: true,
      }],
    },
  },
  "GET /api/v1/agent/oauth/probe?engine_kind=claude_code": {
    status: 200,
    body: {
      engine_kind: "claude_code",
      cli_installed: false,
      cli_path: null,
      cli_version: null,
      logged_in: false,
      auth_method: null,
      account_ref: null,
      account_label: null,
      plan_tier: null,
      state_dir: null,
      limits: [],
      available_models: [],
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
      await page.getByRole("listitem", { name: /网关 8 ·/ }).waitFor();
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
    name: "添加智能体接入对话框展开模型路由后，内容可滚动到底，底部按钮始终可见",
    viewports: "both",
    a11y: true,
    path: PATH,
    api: OAUTH_PROBE_NOT_INSTALLED,
    ready: sectionReady,
    act: async (page) => {
      await page.getByRole("button", { name: "添加接入" }).click();
      const dialog = page.getByRole("dialog", { name: "添加接入" });
      await expect(dialog.getByRole("textbox", { name: "上游 API 密钥" })).toBeVisible();
      await dialog.getByRole("button", { name: "高级模型路由" }).click();
      const last = dialog.getByRole("combobox", { name: "智能体引擎" });
      await last.scrollIntoViewIfNeeded();
      await expect(last).toBeInViewport({ ratio: 1 });
      await expect(dialog.getByRole("button", { name: "取消" })).toBeInViewport({ ratio: 1 });
      await expect(dialog.getByRole("button", { name: "测试连接" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "删除智能体接入前弹出确认，说明删除的对象",
    path: PATH,
    api: MANY_AGENT_CONNECTIONS,
    ready: async (page) => {
      await sectionReady(page);
      await page.getByRole("listitem", { name: /网关 2 ·/ }).waitFor();
    },
    act: async (page) => {
      await page.getByRole("listitem", { name: /网关 2 ·/ }).getByRole("button", { name: "删除" }).click();
      const dialog = page.getByRole("alertdialog", { name: "删除智能体接入" });
      await expect(dialog).toContainText("自建 Anthropic 兼容网关 2");
      await expect(dialog.getByRole("button", { name: "删除接入" })).toBeVisible();
      await expect(dialog.getByRole("button", { name: "取消" })).toBeFocused();
    },
  },
]);
