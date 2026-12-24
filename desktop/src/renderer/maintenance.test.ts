import { expect, it } from "vitest";
import { maintenance } from "./maintenance";
import type { LocalStatusSnapshot } from "../shared/desktop-bridge";

const failure: LocalStatusSnapshot = {
  generation: 2,
  state: "maintenance",
  failureCause: "data_dir",
  dataDir: "D:\\Studio",
  dataDirSource: "config",
};

it.each([
  ["EACCES", "权限", "write"],
  ["EPERM", "权限", "write"],
  ["ENOSPC", "空间不足", "disk is full"],
  ["ENOENT", "重新连接", "Reconnect"],
  ["ENOTDIR", "指向文件", "points to a file"],
])(
  "explains %s and offers a writable replacement for saved folders",
  (failureErrno, cn, en) => {
    const state = { ...failure, failureErrno };
    expect(maintenance(state, true)).toMatchObject({
      path: failure.dataDir,
      choose: true,
      reset: true,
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
  expect(info).toMatchObject({ choose: true, reset: false });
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
    path: failure.dataDir,
  });
  expect(info.reason).toContain("ARCREEL_DATA_DIR");
  expect(info.reason).toContain("unset");
});

it("retains the diagnosis and offers the installer when runtime files are missing", () => {
  expect(
    maintenance(
      {
        ...failure,
        failureCause: "missing_runtime",
        conclusion: { zh: "缺少运行环境", en: "Missing runtime" },
      },
      true,
    ),
  ).toMatchObject({
    path: undefined,
    choose: false,
    reset: false,
    installer: true,
    reason: "缺少运行环境",
  });
});
