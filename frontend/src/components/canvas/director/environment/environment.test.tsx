import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { EquirectangularReflectionMapping, Matrix4, SRGBColorSpace, Vector3 } from "three";
import { initialScene } from "../layout-presets";
import { EnvironmentPanel } from "../EnvironmentPanel";
import { crowdTransforms } from "./Crowd";
import { disposeMedia, loadGLB, loadMedia } from "./loader";

const shot = { projectName: "demo", episode: 1, resourceId: "E1S01" };
const model = `${"a".repeat(64)}.glb`;
const panorama = `${"b".repeat(64)}.png`;

afterEach(() => vi.unstubAllGlobals());

function triangle(uri?: string) {
  const json = JSON.stringify({
    asset: { version: "2.0" }, buffers: [{ uri, byteLength: 36 }],
    bufferViews: [{ buffer: 0, byteLength: 36 }],
    accessors: [{ bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [1, 1, 0] }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0 } }] }],
    nodes: [{ mesh: 0 }], scenes: [{ nodes: [0] }],
  });
  const header = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4));
  const file = new ArrayBuffer(28 + header.length + 36);
  new Uint32Array(file, 0, 5).set([0x46546c67, 2, file.byteLength, header.length, 0x4e4f534a]);
  new Uint8Array(file, 20).set(header);
  new Uint32Array(file, 20 + header.length, 2).set([36, 0x004e4942]);
  new Float32Array(file, 28 + header.length).set([0, 0, 0, 1, 0, 0, 0, 1, 0]);
  return file;
}

it("断网时直接从嵌入的二进制块解析有效网格", async () => {
  const network = vi.fn();
  vi.stubGlobal("fetch", network);
  const group = await loadGLB(triangle());
  expect(group.children[0].type).toBe("Mesh");
  expect(network).not.toHaveBeenCalled();
  disposeMedia(group);
});

it("模型内容不能向加载器指定外部、相对、内联或预先存在的 blob 地址", async () => {
  const network = vi.fn();
  vi.stubGlobal("fetch", network);
  for (const uri of ["https://example.invalid/a", "../textures/a", "data:,x", "blob:other"]) {
    await expect(loadGLB(triangle(uri))).rejects.toThrow();
  }
  await expect(loadMedia(shot, "../wrong.glb", new AbortController().signal)).rejects.toThrow();
  expect(network).not.toHaveBeenCalled();
});

it("全景仅经当前分镜的受管接口加载，不跟随重定向，释放时关闭位图", async () => {
  const network = vi.fn().mockResolvedValue(new Response("image"));
  const close = vi.fn();
  class Bitmap { close = close; }
  vi.stubGlobal("fetch", network);
  vi.stubGlobal("ImageBitmap", Bitmap);
  vi.stubGlobal("createImageBitmap", vi.fn().mockResolvedValue(new Bitmap()));
  const texture = await loadMedia(shot, panorama, new AbortController().signal);
  expect(network).toHaveBeenCalledWith(`/api/v1/projects/demo/episodes/1/shots/E1S01/director/imports/${panorama}`,
    expect.objectContaining({ redirect: "error", mode: "same-origin" }));
  expect(texture).toMatchObject({ mapping: EquirectangularReflectionMapping, colorSpace: SRGBColorSpace });
  disposeMedia(texture);
  expect(close).toHaveBeenCalledOnce();
});

it("群众沿负 Z 轴排列，每行以指定 X 坐标居中", () => {
  const matrices = crowdTransforms({ rows: 2, columns: 3, x: 2, z: -1, spacing: 2 });
  expect(matrices).toHaveLength(6);
  expect(matrices.map((m: Matrix4) => new Vector3().setFromMatrixPosition(m).toArray())).toEqual([
    [0, 0, -1], [2, 0, -1], [4, 0, -1], [0, 0, -3], [2, 0, -3], [4, 0, -3],
  ]);
});

it("复用项目素材并通过草稿编辑历史更新环境，不覆盖上传期间的修改", async () => {
  const edit = vi.fn();
  const scene = initialScene("16:9", []);
  let resolveUpload!: (response: Response) => void;
  const upload = new Promise<Response>((resolve) => { resolveUpload = resolve; });
  const network = vi.fn()
    .mockResolvedValueOnce(Response.json({ files: [model], scenes: ["天空"], binding_token: "token" }))
    .mockReturnValueOnce(upload);
  vi.stubGlobal("fetch", network);
  const { rerender } = render(<EnvironmentPanel scene={scene} shot={shot} edit={edit} />);
  const select = await screen.findByRole("combobox", { name: "场景模型" });
  await screen.findByRole("option", { name: /aaaa/ });
  fireEvent.change(select, { target: { value: model } });
  expect(edit).toHaveBeenCalledWith(expect.objectContaining({ environment: expect.objectContaining({ model }) }));
  fireEvent.change(screen.getByRole("combobox", { name: "从场景图导入" }), { target: { value: "天空" } });
  fireEvent.click(screen.getByRole("button", { name: "导入全景" }));
  const changed = { ...scene, environment: { ...edit.mock.calls[0][0].environment, light: 1.5 } };
  rerender(<EnvironmentPanel scene={changed} shot={shot} edit={edit} />);
  resolveUpload(Response.json({ file: panorama }));
  await waitFor(() => expect(edit).toHaveBeenCalledTimes(2));
  const body = network.mock.calls[1][1].body;
  expect(body.get("scene")).toBe("天空");
  expect(body.get("binding_token")).toBe("token");
  expect(edit.mock.calls[1][0].environment).toMatchObject({ model, light: 1.5, panorama });
});
