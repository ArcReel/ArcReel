import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { VersionInfo } from "@/api";
import { VersionActions } from "./CandidateVersions";

it("版本操作保留保存入口，并从评估进度切换到评分和优选标记", () => {
  const version = { version: 2, filename: "a", created_at: "2026-02-01", file_size: 1, is_current: true };
  const view = (info: VersionInfo) => <VersionActions project="demo" resource="videos" id="X" info={info} />;
  const { rerender } = render(view({ ...version, evaluation_state: "pending" }));
  expect(screen.getByRole("status")).toHaveTextContent("评估中…");
  rerender(view({ ...version, evaluation: { score: 83, confidence: 1, auto_selected: true } }));
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  expect(screen.getByText("83分")).toBeVisible();
  expect(screen.getByText("自动优选")).toBeVisible();
  expect(screen.getByRole("button", { name: "保存到项目素材库 · v2" })).toBeEnabled();
});
