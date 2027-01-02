import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { apiTransport } from "@/api/transport";
import { seedTasks } from "@/test/task-state";
import { useTasksStore } from "@/stores/tasks-store";
import { AssetViewsStrip } from "./AssetViewsStrip";

const owner = { projectName: "Demo", name: "A & B", derivative: "closeup" };

beforeEach(() => {
  vi.spyOn(API, "getVersions").mockResolvedValue({
    resource_type: "character_views",
    resource_id: "",
    current_version: 0,
    versions: [],
  });
});

afterEach(() => {
  seedTasks([]);
  useTasksStore.setState({ optimisticMarks: new Map() });
  vi.restoreAllMocks();
});

it("没有多角度图时默认折叠并标明可选，展开后无主图仍可上传", async () => {
  render(<AssetViewsStrip {...owner} busy={false} hasPrimary={false} />);
  expect(screen.getByText("可选")).toBeVisible();
  expect(screen.getByTestId("asset-views-generate-pack")).toBeDisabled();
  expect(screen.getByText(/先生成或上传当前造型/)).toBeVisible();
  expect(screen.queryByTestId("asset-view-slot-side")).not.toBeInTheDocument();

  await userEvent.click(screen.getByTestId("asset-views-toggle"));
  for (const slot of ["closeup", "side", "back"]) {
    expect(screen.getByTestId("asset-view-slot-" + slot)).toBeVisible();
  }
  await userEvent.click(screen.getByRole("button", { name: /侧面.*更多操作/ }));
  expect(await screen.findByRole("menuitem", { name: "上传" })).toBeVisible();
});

it("生成浮层支持自由勾选角度、展示 4K 拆图策略与单槽降级", async () => {
  vi.spyOn(API, "previewAssetViews").mockImplementation(async (_owner, slots) => ({
    calls: 1,
    mode: slots.length > 1 ? "grid_4k" : "per_slot",
    resolution: slots.length > 1 ? "4K" : "2K",
    prompts: ["p"],
    estimated_cost: { USD: slots.length > 1 ? 0.28 : 0.14 },
    slots,
    unpriced_count: 0,
  }));
  const generate = vi.spyOn(API, "generateAssetViews").mockResolvedValue({ task_id: "view-1", deduped: false });
  vi.spyOn(useTasksStore.getState(), "refreshTasks").mockResolvedValue(undefined);

  render(
    <AssetViewsStrip
      {...owner}
      busy={false}
      hasPrimary
      statuses={{ closeup: { status: "stale", path: "characters/views/A/base/closeup.png" } }}
      evaluations={{
        "A & B/look-closeup/closeup": [
          {
            resource_type: "character_views",
            version: 1,
            score: 48,
            confidence: 0.9,
            rubric_version: 3,
            low_confidence: false,
            model: "openai/gpt-eval",
            input_mode: "image",
            auto_selected: false,
          },
        ],
      }}
    />,
  );
  const card = within(screen.getByTestId("asset-view-slot-closeup"));
  expect(card.getByText("已过期")).toBeVisible();
  expect(card.getByText("48分")).toBeVisible();

  await userEvent.click(card.getByRole("img"));
  expect(await screen.findByRole("dialog")).toBeVisible();
  await userEvent.keyboard("{Escape}");

  // Opening the generate popover pre-selects missing slots (side + back) and shows 4K 2x2 mode
  await userEvent.click(screen.getByTestId("asset-views-generate-pack"));
  expect(await screen.findByText(/4K 四宫格拆图/)).toBeVisible();
  expect(screen.getByTestId("asset-views-pick-closeup")).not.toBeChecked();
  expect(screen.getByTestId("asset-views-pick-side")).toBeChecked();
  expect(screen.getByTestId("asset-views-pick-back")).toBeChecked();

  // Unchecking back leaves only side -> single-slot 2K call
  await userEvent.click(screen.getByTestId("asset-views-pick-back"));
  expect(await screen.findByText(/单张 2K 生成/)).toBeVisible();
  await userEvent.click(screen.getByTestId("asset-views-generate-confirm"));
  expect(generate).toHaveBeenCalledWith(owner, ["side"], "side");
});

it("空槽位点击打开确认浮层，不直接发起付费生成", async () => {
  vi.spyOn(API, "previewAssetViews").mockResolvedValue({
    calls: 1,
    mode: "per_slot",
    resolution: "2K",
    prompts: ["single"],
    estimated_cost: { USD: 0.14 },
    slots: ["side"],
    unpriced_count: 0,
  });
  const generate = vi.spyOn(API, "generateAssetViews").mockResolvedValue({ task_id: "view-2", deduped: false });
  vi.spyOn(useTasksStore.getState(), "refreshTasks").mockResolvedValue(undefined);

  render(
    <AssetViewsStrip
      {...owner}
      busy={false}
      hasPrimary
      statuses={{ closeup: { status: "current", path: "characters/views/A/base/closeup.png" } }}
    />,
  );
  await userEvent.click(screen.getByRole("button", { name: "添加侧面" }));
  expect(generate).not.toHaveBeenCalled();
  const confirm = await screen.findByRole("button", { name: /生成侧面.*0\.14/ });
  await userEvent.click(confirm);
  expect(generate).toHaveBeenCalledWith(owner, ["side"], "side");
});

it("版本历史以卡片内浮层展示评分并支持切换版本", async () => {
  vi.spyOn(API, "getVersions").mockImplementation(async (_project, _kind, resourceId) => {
    if (resourceId.endsWith("/closeup")) {
      return {
        resource_type: "character_views",
        resource_id: resourceId,
        current_version: 2,
        versions: [
          {
            version: 2,
            file: "versions/characters/views/closeup_v2.png",
            filename: "closeup_v2.png",
            file_size: 1024,
            created_at: "2027-01-02T10:00:00Z",
            prompt: "v2",
            is_current: true,
            evaluation: {
              score: 92,
              confidence: 0.9,
              rubric_version: 3,
              low_confidence: false,
              model: "openai/gpt-eval",
              input_mode: "image",
              auto_selected: false,
            },
          },
          {
            version: 1,
            file: "versions/characters/views/closeup_v1.png",
            filename: "closeup_v1.png",
            file_size: 1024,
            created_at: "2027-01-02T09:00:00Z",
            prompt: "v1",
            is_current: false,
            evaluation: {
              score: 64,
              confidence: 0.85,
              rubric_version: 3,
              low_confidence: false,
              model: "openai/gpt-eval",
              input_mode: "image",
              auto_selected: false,
            },
          },
        ],
      };
    }
    return { resource_type: "character_views", resource_id: resourceId, current_version: 0, versions: [] };
  });
  const restore = vi.spyOn(API, "restoreVersion").mockResolvedValue({
    success: true,
    file_path: "characters/views/A/base/closeup.png",
  });

  render(
    <AssetViewsStrip
      {...owner}
      busy={false}
      hasPrimary
      statuses={{ closeup: { status: "current", path: "characters/views/A/base/closeup.png" } }}
    />,
  );
  const trigger = await screen.findByTestId("asset-view-versions-closeup");
  expect(trigger).toHaveTextContent("v2/2");
  await userEvent.click(trigger);
  expect(await screen.findByText("正脸特写 · 历史版本")).toBeVisible();
  expect(screen.getByText("64分")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: /^v1/ }));
  expect(restore).toHaveBeenCalledWith("Demo", "character_views", "A & B/look-closeup/closeup", 1);
});

it("视图接口保留造型坐标并逐段编码版本路径", async () => {
  vi.restoreAllMocks();
  const request = vi.spyOn(apiTransport, "request").mockResolvedValue({});
  await API.previewAssetViews(owner, ["back"], undefined, "back");
  expect(request).toHaveBeenLastCalledWith(
    "/projects/Demo/characters/A%20%26%20B/views/preview?derivative=closeup&slot=back",
    expect.anything(),
  );
  await API.getVersions("Demo", "character_views", "A & B/look-closeup/back");
  expect(request).toHaveBeenLastCalledWith(
    "/projects/Demo/versions/character_views/A%20%26%20B/look-closeup/back",
    expect.anything(),
  );
});
