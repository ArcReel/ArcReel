import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { expect, it, vi } from "vitest";
import {
  createLocalCapabilities,
  createRemoteCapabilities,
  probeErrors,
} from "../../shared/desktop-bridge";
import { normalizeRemoteUrl, TargetStore } from "../target-store";
import { probeRemote } from "../remote-probe";

it("canonicalizes HTTP origins and preserves deployment paths", () => {
  expect(normalizeRemoteUrl(" https://HOST:443/path///?x=1#test ")).toBe(
    "https://host/path",
  );
  expect(normalizeRemoteUrl("http://[::1]:1234/")).toBe("http://[::1]:1234");
});

it.each([
  "file:///tmp",
  "javascript:alert(1)",
  "data:,abc",
  "http://me@host",
  "https://@host",
  "http://user:pw@host",
  "https:///path",
  "http:",
  "abc",
  "",
])("rejects %j", async (value) => {
  expect(() => normalizeRemoteUrl(value)).toThrow();
  expect(await probeRemote(value)).toEqual({
    ok: false,
    error: probeErrors.invalid,
  });
});

it("persists the selection, deduplicates normalized URLs and forgets an active target safely", () => {
  const dir = mkdtempSync(join(tmpdir(), "targets-"));
  try {
    const store = new TargetStore(dir);
    expect(store.getActive()).toEqual({ kind: "local" });
    const a = store.upsertAndActivate({ label: "First", baseUrl: "http://a" });
    store.setLocal();
    const next = new TargetStore(dir);
    expect(next.getActive()).toEqual({ kind: "local" });
    next.upsertAndActivate({ label: "Edited", baseUrl: "http://A:80/?foo" });
    expect(next.list()).toEqual([{ ...a, label: "Edited" }]);
    const b = next.upsertAndActivate({ label: "", baseUrl: "https://b" });
    expect(b.id).not.toBe(a.id);
    expect(() => next.updateUrl(b.id, "http://a/")).toThrow();
    next.updateUrl(b.id, "https://c/");
    next.remove(a.id);
    const again = new TargetStore(dir);
    expect(again.getActive()).toEqual({ kind: "remote", id: b.id });
    expect(again.list()).toEqual([{ ...b, baseUrl: "https://c" }]);
    again.remove(b.id);
    expect(new TargetStore(dir).getActive()).toEqual({ kind: "local" });
    writeFileSync(join(dir, "targets.json"), "{");
    expect(new TargetStore(dir).getActive()).toEqual({ kind: "local" });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

it("probes public endpoints only, including older servers and connection failures", async () => {
  const paths: string[] = [];
  const deadlines = new Map<number, AbortController>();
  let health = '{"status":"ok"}';
  let versioned = "";
  let auth = '{"enabled":true}';
  const server = createServer((req, res) => {
    paths.push(req.url!);
    const body =
      req.url === "/health"
        ? health
        : req.url === "/api/v1/health"
          ? versioned
          : auth;
    if (body === "hang") {
      deadlines.get(req.url === "/health" ? 5000 : 800)?.abort();
      return;
    }
    res.writeHead(body ? 200 : 404).end(body);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") throw Error("No listener");
  const url = "http://127.0.0.1:" + address.port;
  const timeout = vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
    const controller = new AbortController();
    deadlines.set(ms, controller);
    return controller.signal;
  });
  try {
    expect(await probeRemote(url)).toEqual({ ok: true, authEnabled: true });
    auth = '{"enabled":false}';
    expect(await probeRemote(url)).toEqual({ ok: true, authEnabled: false });
    auth = "";
    expect(await probeRemote(url)).toEqual({ ok: true, authEnabled: null });
    auth = '{"auth_enabled":true}';
    expect(await probeRemote(url)).toEqual({
      ok: false,
      error: probeErrors.server,
    });
    for (health of ["", "not JSON", '{"status":"down"}'])
      expect(await probeRemote(url)).toEqual({
        ok: false,
        error: probeErrors.server,
      });
    health = "hang";
    expect(await probeRemote(url)).toEqual({
      ok: false,
      error: probeErrors.timeout,
    });
    expect(paths).toEqual([
      ...Array(3)
        .fill(["/health", "/api/v1/auth/status", "/api/v1/health"])
        .flat(),
      "/health",
      "/api/v1/auth/status",
      "/health",
      "/api/v1/health",
      "/health",
      "/health",
      "/health",
    ]);
    auth = "";
    for (const version of ["0.40.2", "v0.9.0", "1.0.0-rc.1"]) {
      health = JSON.stringify({ status: "ok", version });
      expect(await probeRemote(url)).toEqual({
        ok: true,
        authEnabled: null,
        legacyVersion: version,
      });
    }
    for (const version of ["1.0.0", "1.0.1-beta", "2.0.0", "not a version"]) {
      health = JSON.stringify({ status: "ok", version });
      expect(await probeRemote(url)).toEqual({ ok: true, authEnabled: null });
    }
    versioned = '{"status":"ok","version":"0.39.0"}';
    for (health of ['{"status":"ok"}', ""])
      expect(await probeRemote(url)).toMatchObject({
        ok: true,
        legacyVersion: "0.39.0",
        authEnabled: null,
      });
    versioned = "hang";
    health = '{"status":"ok"}';
    expect(await probeRemote(url)).toEqual({ ok: true, authEnabled: null });
  } finally {
    timeout.mockRestore();
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
  expect(await probeRemote(url)).toEqual({
    ok: false,
    error: probeErrors.unreachable,
  });
});

it("offers switching on both targets and limits remote integrations", () => {
  expect(createLocalCapabilities().remoteConnections).toBe(true);
  expect(createRemoteCapabilities()).toEqual({
    windowChrome: true,
    appUpdater: true,
    revealFile: true,
    jianyingDirectExport: true,
    remoteConnections: true,
    keepAwake: false,
    localDataDir: false,
    localDiagnostics: false,
    externalAgentLoopback: false,
  });
});
