import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { StudioLobby } from "./StudioLobby";

afterEach(() => {
  vi.restoreAllMocks();
});

it("区分项目列表加载、失败和空列表，重试后清除失败信息", async () => {
  vi.spyOn(API, "listProjects").mockRejectedValueOnce(new Error("网络中断")).mockResolvedValue({ projects: [] });
  render(<StudioLobby />);
  expect(screen.getByText("加载项目列表…")).toBeInTheDocument();
  expect(await screen.findByRole("alert")).toHaveTextContent("项目列表加载失败：网络中断");
  expect(screen.queryByText("还没有项目")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(screen.getByText("加载项目列表…")).toBeInTheDocument();
  expect(await screen.findByText("还没有项目")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
