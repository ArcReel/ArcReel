import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "i18next";
import { expect, it, vi } from "vitest";
import type { DirectorActor } from "@/types/director";
import { PosePanel } from "../PosePanel";
import { poseFrame } from "./pose";

const actor: DirectorActor = {
  id: "actor", kind: "actor", pose: "sit", proxy: "red",
  position: [0, 0, 0], rotation: [0, 0, 0, 1], scale: [1, 1, 1],
};

it("选择关节编辑、镜像和局部重置，切换角色时丢弃未提交输入", () => {
  const change = vi.fn<(actor: DirectorActor) => void>();
  const { rerender } = render(<PosePanel actor={actor} onChange={change} />);
  const select = screen.getByRole("combobox");
  fireEvent.change(select, { target: { value: "leftElbow" } });
  const x = screen.getByRole("spinbutton", { name: /X/ });
  fireEvent.change(x, { target: { value: "-110" } });
  fireEvent.blur(x);
  const edited = change.mock.calls[0][0];
  expect(edited).toMatchObject({ id: "actor", pose: "sit", rig: { leftElbow: [-110, 0, 0] } });
  rerender(<PosePanel actor={edited} onChange={change} />);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("dashboard:director_pose_mirror") }));
  expect(change).toHaveBeenLastCalledWith(expect.objectContaining({ rig: { rightElbow: [-110, 0, 0] } }));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("dashboard:director_pose_reset_joint") }));
  expect(poseFrame(change.mock.calls[2][0]).joints).toEqual(poseFrame(actor).joints);
  fireEvent.change(x, { target: { value: "-50" } });
  rerender(<PosePanel actor={{ ...actor, id: "b" }} onChange={change} />);
  expect(screen.getByRole("spinbutton", { name: /X/ })).not.toHaveValue(-50);
  expect(change).toHaveBeenCalledTimes(3);
});

it("手部目标以米为单位调整，提交一次产生一次姿势修改", () => {
  const change = vi.fn<(actor: DirectorActor) => void>();
  render(<PosePanel actor={actor} onChange={change} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "leftHand" } });
  const z = screen.getByRole("spinbutton", { name: /Z/ });
  fireEvent.change(z, { target: { value: "0.3" } });
  fireEvent.blur(z);
  expect(change).toHaveBeenCalledTimes(1);
  expect(poseFrame(change.mock.calls[0][0]).joints.leftHand.z).toBeCloseTo(0.3);
});
