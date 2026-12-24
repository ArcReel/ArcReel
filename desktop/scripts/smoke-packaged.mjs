import { _electron } from "@playwright/test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  readlinkSync,
  rmSync,
} from "node:fs";
import { get } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { parseArgs } from "node:util";
import { distDir, dmg, installer } from "./verify-packaged-artifacts.mjs";

const { values } = parseArgs({
  options: {
    app: { type: "string" },
    dmg: { type: "boolean" },
    installer: { type: "boolean" },
  },
});
const mac = process.platform === "darwin";
assert(mac || process.platform === "win32");
assert(
  Object.keys(values).length <= 1,
  "Choose one of --app, --dmg or --installer",
);
const root = mkdtempSync(join(tmpdir(), "arcreel-"));
const profile = join(root, "profile");
const data = join(root, "中文 工作空间 烟测");
const install = join(root, "installed");
const binary = "ArcReel.app/Contents/MacOS/ArcReel";

function prepare() {
  if (values.app) return resolve(values.app);
  if (values.dmg) {
    assert(mac);
    const mount = join(root, "mount");
    execFileSync("hdiutil", [
      "attach",
      "-readonly",
      "-nobrowse",
      "-mountpoint",
      mount,
      join(distDir, dmg),
    ]);
    try {
      execFileSync("ditto", [
        join(mount, "ArcReel.app"),
        join(root, "ArcReel.app"),
      ]);
    } finally {
      execFileSync("hdiutil", ["detach", mount]);
    }
    return join(root, binary);
  }
  if (values.installer) {
    assert(!mac);
    const start = performance.now();
    // NSIS treats everything after /D= as an unquoted path.
    execFileSync(
      join(distDir, installer),
      ["/S", "/currentuser", "/D=" + install],
      { windowsVerbatimArguments: true },
    );
    const elapsed = performance.now() - start;
    assert(
      existsSync(join(install, "Uninstall ArcReel.exe")),
      "Missing NSIS uninstaller",
    );
    console.log(`PASS silent install in ${Math.round(elapsed)} ms`);
    return join(install, "ArcReel.exe");
  }
  return mac
    ? join(distDir, "mac-arm64", binary)
    : join(distDir, "win-unpacked/ArcReel.exe");
}

function snapshot(runtime) {
  const files = new Map();
  for (const path of readdirSync(runtime, { recursive: true })) {
    const full = join(runtime, path);
    const stat = lstatSync(full, { bigint: true });
    if (stat.isDirectory()) continue;
    const hash = stat.isSymbolicLink()
      ? readlinkSync(full)
      : createHash("sha256").update(readFileSync(full)).digest("hex");
    files.set(path, [hash, stat.mtimeNs, stat.mode]);
  }
  return files;
}

function status(url, host) {
  return new Promise((resolve, reject) => {
    get(
      url,
      { headers: { Host: host }, signal: AbortSignal.timeout(10000) },
      (response) => {
        response.resume();
        resolve(response.statusCode);
      },
    ).on("error", reject);
  });
}

async function stream(page) {
  await page.evaluate(async () => {
    const api = "/api/v1/projects";
    const project = api + "/smoke";
    async function write(path, method, body) {
      const result = await fetch(path, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!result.ok) throw Error(await result.text());
    }
    await write(api, "POST", {
      name: "smoke",
      title: "Before",
      generation_mode: "storyboard",
    });
    const events = new EventSource(project + "/events/stream");
    try {
      await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(Error("SSE timeout")), 25000);
        events.onerror = () => reject(Error("SSE connection failed"));
        events.addEventListener(
          "snapshot",
          () => {
            events.addEventListener("changes", ({ data }) => {
              const batch = JSON.parse(data);
              if (batch.project_name === "smoke" && batch.changes.length) {
                clearTimeout(timeout);
                resolve();
              }
            });
            write(project, "PATCH", { title: "After" }).catch(reject);
          },
          { once: true },
        );
      });
    } finally {
      events.close();
    }
  });
  console.log("PASS SSE snapshot → changes");
}

async function video(page, runtime) {
  const bins = join(
    runtime,
    mac ? "python/lib/python3.14" : "python/Lib",
    "site-packages/imageio_ffmpeg/binaries",
  );
  const ffmpeg = join(
    bins,
    readdirSync(bins).find((name) => name.startsWith("ffmpeg-")),
  );
  const folder = join(data, "projects/smoke/videos");
  mkdirSync(folder, { recursive: true });
  execFileSync(ffmpeg, [
    "-loglevel",
    "error",
    "-f",
    "lavfi",
    "-i",
    "testsrc2=size=320x180:rate=24",
    "-t",
    "4",
    "-c:v",
    "libx264",
    "-movflags",
    "+faststart",
    join(folder, "seek.mp4"),
  ]);
  const url = "arcreel-app://local/api/v1/files/smoke/videos/seek.mp4";
  const [response] = await Promise.all([
    page.waitForResponse((res) => res.url() === url && res.status() === 206, {
      timeout: 20000,
    }),
    page.evaluate(
      (src) =>
        new Promise((resolve, reject) => {
          const el = document.createElement("video");
          document.body.append(el);
          const timeout = setTimeout(
            () => reject(Error("Video seek timeout")),
            20000,
          );
          el.onerror = () => reject(Error(el.error?.message || "Video failed"));
          el.onloadedmetadata = () => {
            el.currentTime = 2;
          };
          el.onseeked = () => {
            clearTimeout(timeout);
            if (el.currentTime !== 2 || !el.videoWidth)
              reject(Error("Video seek failed"));
            el.remove();
            resolve();
          };
          el.src = src;
        }),
      url,
    ),
  ]);
  assert.match(response.headers()["content-range"], /^bytes \d+-\d+\/\d+$/);
  console.log(
    "PASS video seek to 2s, HTTP 206",
    response.headers()["content-range"],
  );
}

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    if (error.code === "EPERM") return true;
    if (error.code !== "ESRCH") throw error;
    return false;
  }
}

// Track the entire POSIX process group, and remember Windows descendants even
// after the sidecar exits and the OS reparents them.
function sidecarTree() {
  const prefix = "__ARCREEL_BOOT__:";
  const boot = readFileSync(join(profile, "logs/desktop.log"), "utf8")
    .split("\n")
    .filter((line) => line.startsWith(prefix))
    .map((line) => JSON.parse(line.slice(prefix.length)))
    .findLast((event) => event.stage === "boot");
  assert(boot?.pid > 0 && alive(boot.pid), "Missing live sidecar");
  const pids = new Set([boot.pid]);
  const listing = mac
    ? execFileSync("ps", ["-axo", "pid=,ppid="], { encoding: "utf8" })
    : execFileSync(
        "powershell.exe",
        [
          "-NoProfile",
          "-Command",
          'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.ParentProcessId)" }',
        ],
        { encoding: "utf8" },
      );
  const rows = listing
    .trim()
    .split(/\r?\n/)
    .map((row) => row.trim().split(/\s+/).map(Number));
  let count;
  do {
    count = pids.size;
    for (const [pid, parent] of rows) if (pids.has(parent)) pids.add(pid);
  } while (count !== pids.size);
  console.log("Tracking sidecar tree", [...pids]);
  return () => (mac && alive(-boot.pid)) || [...pids].some(alive);
}

async function smoke(executablePath) {
  const runtime = resolve(
    dirname(executablePath),
    mac ? "../Resources/runtime" : "resources/runtime",
  );
  console.log("Testing", executablePath);
  const unpacked = join(distDir, "win-unpacked/resources/runtime");
  const compareBuild = values.installer && existsSync(unpacked);
  const before = compareBuild ? null : snapshot(runtime);
  const env = {
    ...process.env,
    ARCREEL_DESKTOP_USER_DATA_DIR: profile,
    ARCREEL_DATA_DIR: data,
    OPENAI_API_KEY: "sk-host-polluted-smoke",
    ANTHROPIC_API_KEY: "sk-ant-host-polluted-smoke",
    PYTHONPATH: "/nonexistent/arcreel-polluted-pythonpath",
    HTTP_PROXY: "http://127.0.0.1:1",
    HTTPS_PROXY: "http://127.0.0.1:1",
  };
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.ARCREEL_DESKTOP_RUNTIME_DIR;
  delete env.ARCREEL_DESKTOP_PREFERRED_PORT;
  for (const session of [1, 2]) {
    const start = performance.now();
    const app = await _electron.launch({ executablePath, env });
    let stopped = false;
    try {
      const page = await app.firstWindow();
      await page
        .locator("#maintenance:visible, #app-root button:visible")
        .first()
        .waitFor({ timeout: 120000 });
      assert.match(
        page.url(),
        /^arcreel-app:\/\/local\//,
        "Entered maintenance instead of workspace",
      );
      const info = await page.evaluate(async () => {
        const host = window.arcreelDesktop;
        return {
          version: host.bridgeVersion,
          mode: host.mode,
          external: host.capabilities.externalAgentLoopback,
          url: host.target.loopbackUrl,
          path: (await host.fs.getDataDirInfo()).path,
        };
      });
      assert.equal(info.version, 1);
      assert.equal(info.mode, "local");
      assert.equal(info.path, data);
      assert.equal(info.external, true);
      assert.match(info.url, /^http:\/\/127\.0\.0\.1:\d+$/);
      console.log(
        `PASS session ${session} ready in ${Math.round(performance.now() - start)} ms, ${info.url}, ${info.path}`,
      );
      if (session === 1) {
        assert.equal(await status(info.url, "127.0.0.1"), 200);
        assert.equal(await status(info.url, "evil.example"), 403);
        console.log("PASS loopback Host 200 / forged Host 403");
        await stream(page);
        await video(page, runtime);
        await page.evaluate(() => localStorage.setItem("smoke", "persisted"));
        const survivors = sidecarTree();
        await app.close();
        stopped = true;
        assert(!survivors(), "Sidecar survived quit");
        console.log("PASS normal quit, 0 survivors");
      } else {
        assert.equal(
          await page.evaluate(() => localStorage.getItem("smoke")),
          "persisted",
        );
        console.log("PASS localStorage survived full restart");
        const pid = await app.evaluate(() => process.pid);
        const survivors = sidecarTree();
        const killTime = performance.now();
        if (mac) process.kill(pid, "SIGKILL");
        else execFileSync("taskkill.exe", ["/F", "/PID", String(pid)]);
        stopped = true;
        while (
          (alive(pid) || survivors()) &&
          performance.now() - killTime < 5000
        )
          await delay(25);
        const elapsed = performance.now() - killTime;
        assert(
          elapsed <= 5000 && !alive(pid) && !survivors(),
          "Process tree survived forced shutdown",
        );
        console.log(
          `PASS forced shutdown in ${Math.round(elapsed)} ms, 0 survivors`,
        );
      }
    } finally {
      if (!stopped) await app.close();
    }
  }
  const after = snapshot(runtime);
  assert(after.size > 0 && after.size <= 16000, "Runtime exceeds file budget");
  const expected = before ?? snapshot(unpacked);
  assert.equal(after.size, expected.size, "Runtime file count changed");
  for (const [name, digest] of expected) {
    if (before) {
      assert.deepEqual(after.get(name), digest, "Runtime mutation: " + name);
    } else {
      assert.equal(
        after.get(name)?.[0],
        digest[0],
        "Installed runtime mismatch: " + name,
      );
    }
  }
  console.log(`PASS runtime immutability, ${after.size} files, 0 changes`);
}

try {
  await smoke(prepare());
} finally {
  const uninstall = join(install, "Uninstall ArcReel.exe");
  if (values.installer && existsSync(uninstall)) {
    execFileSync(uninstall, ["/S", "/currentuser", "_?=" + install], {
      windowsVerbatimArguments: true,
    });
    assert(!existsSync(join(install, "ArcReel.exe")), "NSIS uninstall failed");
    console.log("PASS silent uninstall");
  }
  rmSync(root, { recursive: true, force: true, maxRetries: 8 });
}
