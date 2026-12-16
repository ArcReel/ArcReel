import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { join, resolve } from "node:path";
import { json } from "node:stream/consumers";
import { expect, test as base, type APIRequestContext, type Page } from "@playwright/test";

const repo = resolve(import.meta.dirname, "../../..");
const api = "/api/v1";
const model = "gemini-aistudio/gemini-3.1-flash-image";
const result = readFileSync(new URL("../../public/android-chrome-192x192.png", import.meta.url));
type Instance = { base_url: string; data_dir: string };
type Submission = { images: Buffer[]; prompt: string };
type DirectorState = {
  revision: number;
  scene: { active_camera_id: string; objects: { position: number[]; pose?: string }[] };
  scene_digest: string;
  applied: { image_digest: string; scene_digest: string; mapping: { name: string }[] } | null;
};

function run(script: string, ...args: string[]) {
  return execFileSync("uv", ["run", "--frozen", "python", script, ...args], { cwd: repo, encoding: "utf8" });
}

// The normal live backend releases mock tasks without submitting images. Run
// the real worker here and stub only the provider's loopback HTTP transport.
export const test = base.extend<{ calls: Submission[] }, { instance: Instance }>({
  instance: [async ({ browserName }, provide) => {
    expect(browserName).toBe("chromium");
    const data = process.env.DIRECTOR_VERIFY_DIR;
    if (data) {
      run(".agents/skills/verify-arcreel/scripts/instance.py", "doctor", "--data-dir", data);
      await provide(JSON.parse(readFileSync(join(data, "instance.json"), "utf8")) as Instance);
      return;
    }
    const script = "scripts/local_instance.py";
    const instance = JSON.parse(run(script, "start", "--skip-build")) as Instance;
    try {
      await provide(instance);
    } finally {
      run(script, "stop", "--data-dir", instance.data_dir);
    }
  }, { scope: "worker", timeout: 90_000 }],
  baseURL: async ({ instance }, provide) => {
    expect(new URL(instance.base_url).hostname).toBe("127.0.0.1");
    await provide(instance.base_url);
  },
  calls: [async ({ request, context, baseURL, instance }, provide, info) => {
    expect(baseURL).toBe(instance.base_url);
    await context.route((url) => url.protocol.startsWith("http") && url.origin !== baseURL, (route) => route.abort());
    const calls: Submission[] = [];
    const server = createServer((req, res) => {
      if (req.method !== "POST" || !req.url?.endsWith(":generateContent")) {
        res.writeHead(404).end();
        return;
      }
      type Part = { text?: string; inlineData?: { data: string } };
      void json(req).then((body) => {
        const { contents } = body as { contents: { parts: Part[] }[] };
        const parts = contents.flatMap(({ parts }) => parts);
        calls.push({
          images: parts.flatMap((p) => p.inlineData ? [Buffer.from(p.inlineData.data, "base64")] : []),
          prompt: parts.map((p) => p.text ?? "").join(""),
        });
        const inlineData = { mimeType: "image/png", data: result.toString("base64") };
        res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({
          candidates: [{ content: { role: "model", parts: [{ inlineData }] }, finishReason: "STOP" }],
        }));
      }).catch(() => res.writeHead(400).end());
    });
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    try {
      const address = server.address();
      if (!address || typeof address === "string") throw new Error("No loopback port");
      const credentials = `${api}/providers/gemini-aistudio/credentials`;
      const { id } = await post<{ id: number }>(request, credentials, {
        name: `Director ${address.port}`, api_key: "director-local-only", base_url: `http://127.0.0.1:${address.port}`,
      });
      await expect(await request.post(`${credentials}/${id}/activate`)).toBeOK();
      await provide(calls);
      await info.attach("provider-calls.json", {
        body: JSON.stringify(calls.map(({ images, prompt }) => ({ prompt, bytes: images.map((image) => image.length) }))),
        contentType: "application/json",
      });
    } finally {
      server.closeAllConnections();
      server.close();
      if (info.status !== "passed" && process.env.DIRECTOR_VERIFY_DIR) {
        run(".agents/skills/verify-arcreel/scripts/instance.py", "doctor", "--data-dir", process.env.DIRECTOR_VERIFY_DIR);
      }
    }
  }, { auto: true }],
});

async function post<T>(request: APIRequestContext, path: string, data?: unknown) {
  const response = await request.post(path, { data });
  await expect(response).toBeOK();
  return await response.json() as T;
}

export async function createShot(page: Page, instance: Instance, names: string[], ratio = "16:9") {
  const request = page.request;
  const project = `director-${randomUUID().slice(0, 8)}`;
  const root = `${api}/projects/${project}`;
  const folder = join(instance.data_dir, "data/projects", project);
  await expect(await request.post(`${api}/onboarding/seen`, { data: {} })).toBeOK();
  await post(request, `${api}/projects`, {
    name: project, title: project, generation_mode: "storyboard", content_mode: "narration",
    aspect_ratio: ratio, image_provider_i2i: model, image_provider_t2i: model,
  });
  await post(request, `${root}/episodes`, { title: "第一集" });
  const sheets: Buffer[] = [];
  for (const [index, name] of names.entries()) {
    await post(request, `${root}/characters`, { name, description: `${name}在钟楼下` });
    const png = await page.evaluate((index) => {
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d")!;
      ctx.fillStyle = `hsl(${index * 23} 70% 50%)`;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      return canvas.toDataURL().split(",")[1];
    }, index);
    const buffer = Buffer.from(png, "base64");
    sheets.push(buffer);
    await expect(await request.post(`${root}/upload/character`, {
      params: { name }, multipart: { file: { name: "sheet.png", mimeType: "image/png", buffer } },
    })).toBeOK();
  }
  const { script_file } = await post<{ script_file: string }>(request, `${root}/episodes/1/blank-script`, {});
  const { item } = await post<{ item: { segment_id: string } }>(request, `${root}/script-items`, {
    script_file, novel_text: "时钟响了。",
  });
  const id = item.segment_id;
  await expect(await request.patch(`${root}/segments/${id}`, {
    data: { script_file, characters_in_segment: names, image_prompt: "钟楼下的人物" },
  })).toBeOK();
  const director = `${root}/episodes/1/shots/${id}/director`;
  await page.goto(`/app/projects/${project}/episodes/1`);
  return {
    director, folder, id, sheets,
    async read(label: string): Promise<DirectorState> {
      const response = await request.get(director);
      await expect(response).toBeOK();
      const state = await response.json() as DirectorState;
      const script = JSON.parse(readFileSync(join(folder, "scripts/episode_1.json"), "utf8")) as {
        segments: { composition_ref?: DirectorState["applied"] }[];
      };
      const draft: unknown = JSON.parse(readFileSync(join(folder, `director/drafts/1/${id}.json`), "utf8"));
      expect(draft).toMatchObject({ revision: state.revision, scene: state.scene });
      expect(script.segments[0].composition_ref ?? null).toEqual(state.applied);
      await test.info().attach(`${label}.json`, {
        body: JSON.stringify({ state, script, draft }, null, 2), contentType: "application/json",
      });
      return state;
    },
  };
}
