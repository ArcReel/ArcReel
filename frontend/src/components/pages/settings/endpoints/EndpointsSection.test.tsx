import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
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




describe("EndpointsSection", () => {
  beforeEach(stubEndpointsSection);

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
    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
  });

  it("surfaces validation errors on the diagnostics card and blocks saving", async () => {
    const update = vi.spyOn(API, "updateCustomEndpoint");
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
    expect(
      await screen.findByText("不支持递归下降语法", undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    await userEvent.type(screen.getByDisplayValue("Example Video API"), "!");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText(/存在错误，修正后才能保存。/)).toBeInTheDocument();
    expect(update).not.toHaveBeenCalled();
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
