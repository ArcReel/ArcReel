import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import { descriptor } from "@/test/endpoints";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import {
  MINE,
  clickRail,
  makeDefinition,
  renderSection,
  stubEndpointsSection,
  validation,
} from "./endpoints-section-test-utils";

async function importDuplicate(definition: typeof MINE.definition, action: "覆盖" | "导入为副本") {
  vi.mocked(API.validateCustomEndpoint).mockResolvedValue(validation({
    duplicates: [{ id: 7, key: "ce-7", display_name: MINE.display_name, version: "1.0.0", relation: "same" }],
  }));
  await userEvent.click(await screen.findByRole("button", { name: "导入定义" }));
  fireEvent.change(screen.getByLabelText("粘贴端点定义或 workflow"), { target: { value: JSON.stringify(definition) } });
  await userEvent.click(screen.getByRole("button", { name: "识别" }));
  await userEvent.click(await screen.findByRole("button", { name: action }));
}

describe("EndpointsSection", () => {
  beforeEach(stubEndpointsSection);

  it("从社区添加端点直接打开市场端点分类", async () => {
    renderSection("section=endpoints");
    expect(await screen.findByRole("link", { name: "从社区添加端点" }))
      .toHaveAttribute("href", "/app/settings?section=market&type=endpoint");
  });

  it("delivers a copy imported after leaving without navigating until the notification is opened", async () => {
    const write = createDeferred<typeof MINE>();
    vi.spyOn(API, "createCustomEndpoint").mockReturnValue(write.promise);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [descriptor({}), descriptor({ key: "ce-8" })] });
    const { location } = renderSection("section=endpoints&endpoint=new&from=4");
    await importDuplicate(MINE.definition, "导入为副本");
    act(() => location.navigate("/app/studio"));
    const target = "/app/settings?section=endpoints&endpoint=new&from=4";
    act(() => location.navigate(target));
    await screen.findByRole("button", { name: "导入定义" });
    const copy = { ...MINE, id: 8, key: "ce-8" };
    vi.mocked(API.listCustomEndpoints).mockResolvedValue({ endpoints: [MINE, copy] });
    write.resolve(copy);

    await waitFor(() => expect(useAppStore.getState().workspaceNotifications).toHaveLength(1));
    expect(location.history.at(-1)).toBe(target);
    const [note] = useAppStore.getState().workspaceNotifications;
    expect(note.scope).toBe("global");
    act(() => note.action?.onClick());
    expect(location.history.at(-1)).toBe("/app/settings?section=endpoints&endpoint=ce-8&from=4");
    expect(await screen.findByDisplayValue("Example Video API")).toBeVisible();
  });

  it("keeps the later overwrite when a previous import reads back late with the same version", async () => {
    const first = createDeferred<{ endpoints: typeof MINE[] }>();
    const updated = { ...MINE, definition: makeDefinition({
      meta: { ...MINE.definition.meta, hints: { base_url: "https://latest.example" } },
    }) };
    vi.spyOn(API, "updateCustomEndpoint").mockResolvedValueOnce(MINE).mockResolvedValueOnce(updated);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [descriptor({})] });
    renderSection("section=endpoints&endpoint=new");
    await screen.findByRole("button", { name: "导入定义" });
    vi.mocked(API.listCustomEndpoints).mockReturnValueOnce(first.promise).mockResolvedValue({ endpoints: [updated] });

    await importDuplicate(MINE.definition, "覆盖");
    await importDuplicate(updated.definition, "覆盖");
    await screen.findByRole("heading", { name: MINE.display_name });
    const address = () => screen.getByRole("textbox", { name: /默认接口地址/ });
    expect(address()).toHaveValue("https://latest.example");
    await act(async () => first.resolve({ endpoints: [MINE] }));
    expect(address()).toHaveValue("https://latest.example");
  });

  it.each(["{", '{"meta": {}}'])("keeps invalid JSON edits in the leave guard and discards the raw text: %s", async (text) => {
    const update = vi.spyOn(API, "updateCustomEndpoint");
    const { location } = renderSection("section=endpoints&endpoint=ce-7", { guarded: true });
    await screen.findByDisplayValue("Example Video API");
    await userEvent.click(screen.getByRole("button", { name: "JSON" }));
    fireEvent.change(screen.getByRole("textbox", { name: "JSON" }), { target: { value: text } });
    await clickRail("新建端点");
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "继续编辑" }));
    expect(location.history.at(-1)).toBe("/app/settings?section=endpoints&endpoint=ce-7");
    expect(screen.getByRole("textbox", { name: "JSON" })).toHaveValue(text);
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(screen.getByRole("textbox", { name: "JSON" })).toHaveValue(text);
    expect(update).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(JSON.parse((screen.getByRole("textbox", { name: "JSON" }) as HTMLTextAreaElement).value)).toEqual(MINE.definition);
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  });

  it("restores the saved request body and clears parse errors on discard", async () => {
    renderSection("section=endpoints&endpoint=ce-7");
    const body = () => screen.getByRole("textbox", { name: "请求体（JSON）" });
    await screen.findByDisplayValue("Example Video API");
    const original = (body() as HTMLTextAreaElement).value;
    fireEvent.change(body(), { target: { value: '{ "model" : "draft" }' } });
    expect(body()).toHaveValue('{ "model" : "draft" }');
    fireEvent.change(body(), { target: { value: "{" } });
    expect(body()).toBeInvalid();
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(body()).toHaveValue(original);
    expect(body()).toBeValid();
  });

  it("preserves incomplete JSON when a save returns an equivalent request body", async () => {
    const write = createDeferred<typeof MINE>();
    const update = vi.spyOn(API, "updateCustomEndpoint").mockReturnValue(write.promise);
    renderSection("section=endpoints&endpoint=ce-7");
    const body = () => screen.getByRole("textbox", { name: "请求体（JSON）" });
    await screen.findByDisplayValue("Example Video API");
    fireEvent.change(body(), { target: { value: '{"model":"saved"}' } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    const definition = makeDefinition();
    definition.submit.body = { model: "saved" };
    expect(update).toHaveBeenCalledWith(7, definition);
    fireEvent.change(body(), { target: { value: "{" } });
    const saved = { ...MINE, definition };
    vi.mocked(API.listCustomEndpoints).mockResolvedValue({ endpoints: [saved] });
    await act(async () => write.resolve(saved));

    expect(body()).toHaveValue("{");
    expect(body()).toBeInvalid();
    fireEvent.change(screen.getByDisplayValue("Example Video API"), { target: { value: "Draft" } });
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(body()).toHaveValue(JSON.stringify({ model: "saved" }, null, 2));
    expect(body()).toBeValid();
  });

  it("surfaces validation errors on the diagnostics card and blocks saving", async () => {
    const update = vi.spyOn(API, "updateCustomEndpoint").mockResolvedValue(MINE);
    vi.spyOn(API, "validateCustomEndpoint").mockResolvedValue(
      validation({
        errors: [
          {
            path: "poll.extract.video_url[0]",
            code: "jsonpath_recursive_descent",
            message: "不支持递归下降语法",
          },
        ],
      }),
    );
    renderSection("section=endpoints&endpoint=ce-7");
    const path = await screen.findByRole("textbox", { name: "视频地址 1" });
    fireEvent.change(path, { target: { value: "$..video_url" } });
    expect(await screen.findByText("不支持递归下降语法", undefined, { timeout: 4000 })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText(/存在错误，修正后才能保存。/)).toBeInTheDocument();
    expect(update).not.toHaveBeenCalled();

    vi.mocked(API.validateCustomEndpoint).mockResolvedValue(validation());
    fireEvent.change(path, { target: { value: "$.result.video_url" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(screen.queryByText("不支持递归下降语法")).not.toBeInTheDocument();
    await waitFor(() => expect(update).toHaveBeenCalledWith(7, expect.objectContaining({
      poll: expect.objectContaining({ extract: expect.objectContaining({ video_url: ["$.result.video_url"] }) }),
    })));
  });

  it("rejects a duplicate key with a toast without overwriting either row", async () => {
    vi.spyOn(API, "listCustomEndpoints").mockResolvedValue({
      endpoints: [
        {
          ...MINE,
          definition: makeDefinition({
            auth: {
              headers: {
                Authorization: "Bearer {{ api_key }}",
                "X-Token": "abc",
              },
            },
          }),
        },
      ],
    });
    const pushToast = vi.spyOn(useAppStore.getState(), "pushToast");
    renderSection("section=endpoints&endpoint=ce-7");
    const [nameField] = await screen.findAllByLabelText("请求头名称");

    fireEvent.change(nameField, { target: { value: "X-Token" } });

    expect(screen.getAllByLabelText("请求头名称").map((field) => field.getAttribute("value"))).toEqual([
      "Authorization",
      "X-Token",
    ]);
    expect(screen.getAllByLabelText("请求头内容").map((field) => field.getAttribute("value"))).toEqual([
      "Bearer {{ api_key }}",
      "abc",
    ]);
    expect(pushToast).toHaveBeenCalledWith("该名称已被使用，请换一个名称。", "error");
  });
});
