import type { ComponentProps } from "react";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ComfyuiEndpointDefinition, EndpointValidateResponse } from "@/types";
import { API } from "@/api";
import { EndpointImport } from "./EndpointImport";
import { EndpointImportDialog } from "./EndpointImportDialog";

function validation(overrides?: Partial<EndpointValidateResponse>): EndpointValidateResponse {
  return {
    errors: [],
    warnings: [],
    duplicates: [],
    hints: null,
    schema_version: { file: "1.1.0", current: "1.1.0", level: "direct" },
    min_app_version: null,
    import_shape: "endpoint_definition",
    wrapped_definition: null,
    ...overrides,
  };
}

const COMFYUI_DEFINITION: ComfyuiEndpointDefinition = {
  kind: "comfyui",
  schema_version: "1.0.0",
  meta: { name: "ComfyUI workflow", author: "unknown", version: "1.0.0" },
  media_type: "video",
  workflow: { "6": { class_type: "CLIPTextEncode", inputs: { text: "" } } },
  bindings: {},
};

function renderDialog(
  result: EndpointValidateResponse,
  overrides: Partial<ComponentProps<typeof EndpointImportDialog>> = {},
) {
  render(
    <EndpointImportDialog
      open
      fileName="demo.json"
      definition={null}
      validation={result}
      busy={false}
      saving={false}
      pending={false}
      mediaType="video"
      onSourceChange={vi.fn()}
      onSource={vi.fn()}
      onMediaTypeChange={vi.fn()}
      onCreateCopy={vi.fn()}
      onOverwrite={vi.fn()}
      onBindNodes={vi.fn()}
      onCancel={vi.fn()}
      {...overrides}
    />,
  );
}

describe("EndpointImportDialog", () => {
  it("tells the user which ArcReel version the definition needs when the app is older", () => {
    renderDialog(validation({ min_app_version: { required: "0.31.0", current: "0.30.0", satisfied: false } }));

    expect(screen.getByText("该定义需要 ArcReel ≥ 0.31.0，当前为 0.30.0，导入后可能无法正常使用。")).toBeInTheDocument();
  });

  it("does not hold the wrapped workflow's empty bindings against it, since filling them is the next step", () => {
    renderDialog(
      validation({
        import_shape: "comfyui_api_workflow",
        errors: [{ path: "$.bindings", code: "comfyui_binding_required", message: "prompt 与 output 必须绑定" }],
      }),
      { definition: COMFYUI_DEFINITION },
    );

    expect(screen.queryByText("prompt 与 output 必须绑定")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "去绑定节点" })).toBeEnabled();
  });

  it("keeps the file the user picked last, whichever one finishes reading first", async () => {
    const onSource = vi.fn();
    renderDialog(validation(), { onSource });
    const picker = document.querySelector<HTMLInputElement>('input[type="file"]');
    if (picker === null) throw new Error("no file input");
    const slow = new File(["slow"], "slow.json", { type: "application/json" });
    const fast = new File(["fast"], "fast.json", { type: "application/json" });
    let release = () => {};
    vi.spyOn(slow, "text").mockReturnValue(
      new Promise<string>((resolve) => {
        release = () => resolve("slow");
      }),
    );

    await userEvent.upload(picker, slow);
    await userEvent.upload(picker, fast);
    await waitFor(() => expect(onSource).toHaveBeenCalledWith("fast", "fast.json"));
    release();
    await Promise.resolve();

    expect(onSource).toHaveBeenLastCalledWith("fast", "fast.json");
    expect(screen.getByLabelText("粘贴端点定义或 workflow")).toHaveValue("fast");
  });

  it("keeps what the user typed while a file was still being read", async () => {
    const onSource = vi.fn();
    renderDialog(validation(), { onSource });
    const picker = document.querySelector<HTMLInputElement>('input[type="file"]');
    if (picker === null) throw new Error("no file input");
    const slow = new File(["slow"], "slow.json", { type: "application/json" });
    let release = () => {};
    vi.spyOn(slow, "text").mockReturnValue(
      new Promise<string>((resolve) => {
        release = () => resolve("slow");
      }),
    );

    await userEvent.upload(picker, slow);
    const box = screen.getByLabelText("粘贴端点定义或 workflow");
    await userEvent.click(box);
    await userEvent.paste("typed");
    release();
    await Promise.resolve();

    expect(box).toHaveValue("typed");
    expect(onSource).not.toHaveBeenCalled();
  });

  it("revokes the previous result as soon as the source changes, including during a file read", async () => {
    vi.spyOn(API, "validateCustomEndpoint").mockResolvedValue(validation({
      import_shape: "comfyui_api_workflow", wrapped_definition: COMFYUI_DEFINITION,
    }));
    render(<EndpointImport onCancel={vi.fn()} onReview={vi.fn()} />);
    const box = screen.getByLabelText("粘贴端点定义或 workflow");
    await userEvent.click(box);
    await userEvent.paste(JSON.stringify(COMFYUI_DEFINITION.workflow));
    await userEvent.click(screen.getByRole("button", { name: "识别" }));
    expect(await screen.findByRole("button", { name: "去绑定节点" })).toBeEnabled();

    const slow = new File(["slow"], "slow.json", { type: "application/json" });
    vi.spyOn(slow, "text").mockReturnValue(new Promise(() => {}));
    await userEvent.upload(document.querySelector<HTMLInputElement>('input[type="file"]')!, slow);
    expect(screen.getByRole("button", { name: "导入" })).toBeDisabled();

    await userEvent.click(box);
    await userEvent.paste(JSON.stringify(COMFYUI_DEFINITION.workflow));
    await userEvent.click(screen.getByRole("button", { name: "识别" }));
    expect(await screen.findByRole("button", { name: "去绑定节点" })).toBeEnabled();
    await userEvent.type(box, "-edited");
    expect(screen.getByRole("button", { name: "导入" })).toBeDisabled();
  });
});
