import { createServer } from "node:http";
import { once } from "node:events";
import { it, expect, beforeAll, afterAll } from "vitest";
import { localProxy } from "../local-proxy";

const disconnected = Promise.withResolvers<void>();
const server = createServer(async (req, res) => {
  if (req.url === "/events") {
    res.setHeader("content-type", "text/event-stream");
    res.write("data: first\n\n");
    res.on("close", () => disconnected.resolve());
    return;
  }
  if (req.headers.range === "bytes=1-2") {
    res.writeHead(206, {
      "Content-Range": "bytes 1-2/5",
      "Accept-Ranges": "bytes",
      "Set-Cookie": ["a=1", "b=2"],
    });
    return res.end("bc");
  }
  let body = "";
  for await (const chunk of req) body += chunk;
  res.end(
    JSON.stringify({
      url: req.url,
      host: req.headers.host,
      type: req.headers["content-type"],
      body,
    }),
  );
});
let port: number;
beforeAll(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const addr = server.address();
  if (!addr || typeof addr === "string") throw Error();
  port = addr.port;
});
afterAll(() => {
  server.closeAllConnections();
  server.close();
});
const url = "arcreel-app://local/";
it("rejects foreign hosts and unavailable targets", async () => {
  expect(
    (await localProxy(new Request("arcreel-app://local.example/"), port))
      .status,
  ).toBe(404);
  expect((await localProxy(new Request(url))).status).toBe(503);
});
it("rewrites host while preserving path and query", async () => {
  const res = await localProxy(
    new Request(url + "abc?q=a%20b", { headers: { host: "other" } }),
    port,
  );
  expect(await res.json()).toMatchObject({
    url: "/abc?q=a%20b",
    host: "127.0.0.1:" + port,
  });
});
it("retains media ranges and individual cookies", async () => {
  const res = await localProxy(
    new Request(url, { headers: { range: "bytes=1-2" } }),
    port,
  );
  expect(res.status).toBe(206);
  expect(res.headers.getSetCookie()).toEqual(["a=1", "b=2"]);
  expect(res.headers.get("content-range")).toBe("bytes 1-2/5");
  expect(res.headers.get("accept-ranges")).toBe("bytes");
  expect(await res.text()).toBe("bc");
});
it("pipes multipart file bodies", async () => {
  const body = new FormData();
  body.set("upload", new Blob(["sample"]), "test.txt");
  const res = await localProxy(
    new Request(url, { method: "POST", body }),
    port,
  );
  expect(await res.json()).toMatchObject({
    type: expect.stringContaining("multipart/form-data; boundary="),
    body: expect.stringContaining("sample"),
  });
});
it("delivers an event before EOF and aborts the upstream socket", async () => {
  const controller = new AbortController();
  const res = await localProxy(
    new Request(url + "events", { signal: controller.signal }),
    port,
  );
  const reader = res.body!.getReader();
  expect(new TextDecoder().decode((await reader.read()).value)).toBe(
    "data: first\n\n",
  );
  controller.abort();
  await disconnected.promise;
});
