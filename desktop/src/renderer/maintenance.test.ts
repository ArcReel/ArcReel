import { expect, it } from "vitest";
import {
  createRetryGate,
  maintenance,
  retryButtonLabel,
} from "./maintenance";
import type { LocalStatusSnapshot } from "../shared/desktop-bridge";

const failure: LocalStatusSnapshot = {
  generation: 2,
  state: "maintenance",
  failureCause: "data_dir",
  dataDir: "D:\\Studio",
  dataDirSource: "config",
};

it.each([
  ["EACCES", "权限", "write", false],
  ["EPERM", "权限", "write", false],
  ["ENOSPC", "空间不足", "disk is full", true],
  ["ENOENT", "重新连接", "Reconnect", true],
  ["ENOTDIR", "指向文件", "points to a file", false],
])(
  "explains %s and offers a writable replacement for saved folders",
  (failureErrno, cn, en, retry) => {
    const state = { ...failure, failureErrno };
    expect(maintenance(state, true)).toMatchObject({
      path: failure.dataDir,
      choose: true,
      reset: true,
      retry,
      reason: expect.stringContaining(cn),
    });
    expect(maintenance(state, false).reason).toContain(en);
  },
);

it("suggests a subfolder on the actual Windows volume, except for a missing or full drive", () => {
  const state = { ...failure, dataDir: "E:\\", failureErrno: "EPERM" };
  for (const zh of [true, false])
    expect(maintenance(state, zh).reason).toContain("E:\\ArcReel");
  expect(
    maintenance({ ...state, failureErrno: "ENOENT" }, true).reason,
  ).toContain("重新连接");
  expect(
    maintenance({ ...state, failureErrno: "ENOSPC" }, true).reason,
  ).toContain("空间不足");
});

it("offers choose and retry for the default folder without suggesting a redundant reset", () => {
  const info = maintenance(
    { ...failure, dataDirSource: "default", failureErrno: "EACCES" },
    true,
  );
  expect(info).toMatchObject({ choose: true, reset: false, retry: true });
  expect(info.reason).not.toContain("默认目录");
});

it("shows the override and failed path but no ineffective folder actions", () => {
  const info = maintenance(
    { ...failure, dataDirSource: "env", failureErrno: "EPERM" },
    false,
  );
  expect(info).toMatchObject({
    choose: false,
    reset: false,
    retry: true,
    path: failure.dataDir,
  });
  expect(info.reason).toContain("ARCREEL_DATA_DIR");
  expect(info.reason).toContain("unset");
});

it("retains the diagnosis and offers the installer when runtime files or DLLs fail to load", () => {
  for (const failureCause of ["missing_runtime", "dll_load_failed"]) {
    expect(
      maintenance(
        {
          ...failure,
          failureCause,
          conclusion: { zh: "缺少运行环境", en: "Missing runtime" },
        },
        true,
      ),
    ).toMatchObject({
      path: undefined,
      choose: false,
      reset: false,
      retry: true,
      installer: true,
      reason: "缺少运行环境",
    });
  }
});

it("warns against modifying a damaged database in both languages", () => {
  const state = { ...failure, failureCause: "db_corrupt" };
  expect(maintenance(state, true).hint).toContain("备份");
  expect(maintenance(state, false).hint).toContain("backup");
});

it("keeps initial retry enabled, blocks rapid retries during cooldown, and resets cleanly", () => {
  let now = 1000;
  const gate = createRetryGate(2500, () => now);
  expect(gate.disabled()).toBe(false);
  expect(retryButtonLabel("Restart", gate.remainingMs())).toBe("Restart");

  expect(gate.begin()).toBe(true);
  expect(gate.disabled()).toBe(true);
  expect(gate.begin()).toBe(false);

  now = 1600;
  gate.settle();
  expect(gate.disabled()).toBe(true);
  expect(gate.remainingMs()).toBe(1900);
  expect(retryButtonLabel("Restart", gate.remainingMs())).toBe("Restart (2s)");
  expect(gate.begin()).toBe(false);

  now = 3500;
  expect(gate.disabled()).toBe(false);
  expect(retryButtonLabel("Restart", gate.remainingMs())).toBe("Restart");
  expect(gate.begin()).toBe(true);

  gate.reset();
  expect(gate.disabled()).toBe(false);
  expect(gate.remainingMs()).toBe(0);
});
