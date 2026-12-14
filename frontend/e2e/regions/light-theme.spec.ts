import { defineRegionScenarios } from "../support/scenarios.ts";


defineRegionScenarios("浅色主题", [
  {
    name: "项目大厅",
    path: "/app/studio",
    colorScheme: "light",
    viewports: "both",
    a11y: true,
    ready: async (page) => {
      await page.getByRole("heading", { level: 1 }).waitFor();
    },
  },
  {
    name: "设置的通用分区",
    path: "/app/settings?section=general",
    colorScheme: "light",
    a11y: true,
    ready: async (page) => {
      await page.getByRole("combobox", { name: "界面语言" }).waitFor();
    },
  },
]);
