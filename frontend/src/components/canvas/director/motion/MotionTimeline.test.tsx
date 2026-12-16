import { act, fireEvent, render, screen } from "@testing-library/react";
import i18n from "i18next";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import type { DirectorScene } from "@/types/director";
import { MotionTimeline } from "../MotionTimeline";
import { initialScene } from "../layout-presets";

function setup() {
  let saved = initialScene("16:9", ["A"]);
  function Editor() {
    const [scene, setScene] = useState(saved);
    const [time, seek] = useState(0);
    function edit(next: DirectorScene) {
      saved = structuredClone(next);
      setScene(saved);
    }
    return <MotionTimeline scene={scene} edit={edit} timeMs={time} seek={seek} />;
  }
  render(<Editor />);
  return () => saved;
}

const label = (key: string) => i18n.t(`dashboard:director_${key}`);
const click = (key: string) => fireEvent.click(screen.getByRole("button", { name: label(key) }));
const slider = () => screen.getByRole("slider") as HTMLInputElement;

afterEach(() => vi.useRealTimers());

it("分镜时长与预演不一致时允许保留旧轨道或明确按新时长缩放", () => {
  const scene = initialScene("16:9", ["A"]);
  scene.motion = { schema_version: 1, duration_ms: 5000, markers: [2500], tracks: [], follows: [] };
  const edit = vi.fn();
  const seek = vi.fn();
  const timeline = (shotDurationMs: number) => (
    <MotionTimeline scene={scene} edit={edit} timeMs={1250} seek={seek} shotDurationMs={shotDurationMs} />
  );
  const { rerender } = render(timeline(5000));
  expect(screen.queryByRole("button", { name: label("scale_motion") })).not.toBeInTheDocument();
  rerender(timeline(8000));
  click("keep_duration");
  expect(edit).not.toHaveBeenCalled();
  expect(slider().max).toBe("5000");
  rerender(timeline(6000));
  click("scale_motion");
  expect(edit.mock.calls[0][0].motion).toMatchObject({ duration_ms: 6000, markers: [3000] });
  expect(seek).toHaveBeenCalledWith(1500);
});

it("从两帧之间定位相邻帧不跳帧；保留原时长不触发编辑", () => {
  const saved = setup();
  const original = saved();
  fireEvent.change(slider(), { target: { value: "40" } });
  click("next_frame");
  expect(slider().value).toBe("42");
  fireEvent.change(slider(), { target: { value: "44" } });
  click("previous_frame");
  expect(slider().value).toBe("42");
  const duration = screen.getByLabelText(label("duration_ms"));
  fireEvent.change(duration, { target: { value: "8000" } });
  click("keep_duration");
  expect(duration).toHaveValue(5000);
  expect(saved()).toBe(original);
});

it("镜头摇移与变焦分别写入注视和视场角轨，删除最后一帧恢复基础视场角", () => {
  const saved = setup();
  fireEvent.change(screen.getByLabelText(label("motion_target")), { target: { value: "wide" } });
  fireEvent.change(screen.getByLabelText(label("path")), { target: { value: "pan" } });
  click("replace_aim");
  fireEvent.change(screen.getByLabelText(label("property")), { target: { value: "vertical_fov" } });
  click("add_keyframe");
  const fov = screen.getByLabelText(label("fov"));
  fireEvent.change(fov, { target: { value: "72" } });
  fireEvent.blur(fov);
  expect(saved().motion?.tracks.map((track) => track.property)).toEqual(["look_at", "vertical_fov"]);
  expect(saved().motion?.tracks[1].keyframes[0].value).toBe(72);
  click("delete_keyframe");
  expect(saved().motion?.tracks.map((track) => track.property)).toEqual(["look_at"]);
  expect(saved().cameras[0].vertical_fov).toBe(40);
});

it("编辑关键帧写入草稿而不改基础位置，拖动、标记、缩放和删除后能读回", () => {
  const saved = setup();
  const original = saved().objects[0].position[0];
  click("add_keyframe");
  fireEvent.change(slider(), { target: { value: "2500" } });
  click("add_keyframe");
  const x = screen.getByLabelText(`${label("position")} X`);
  fireEvent.change(x, { target: { value: "3" } });
  fireEvent.blur(x);
  click("add_marker");
  expect(saved().objects[0].position[0]).toBe(original);
  expect(saved().motion?.tracks[0].keyframes[1]).toEqual({ time_ms: 2500, value: [3, 0, 0] });
  const duration = screen.getByLabelText(label("duration_ms"));
  fireEvent.change(duration, { target: { value: "2000" } });
  fireEvent.blur(duration);
  expect(saved().motion?.duration_ms).toBe(5000);
  click("scale_motion");
  expect(saved().motion?.markers).toEqual([1000]);
  expect(slider().value).toBe("1000");
  click("delete_keyframe");
  expect(saved().motion?.tracks[0].keyframes).toHaveLength(1);
});

it("切到相机设置跟随，逐帧与播放暂停不改草稿", () => {
  const saved = setup();
  fireEvent.change(screen.getByLabelText(label("motion_target")), { target: { value: "wide" } });
  fireEvent.change(screen.getByLabelText(label("follow")), { target: { value: saved().objects[0].id } });
  const scene = saved();
  expect(scene.motion?.follows[0]).toMatchObject({ target_id: "wide", subject_id: scene.objects[0].id });
  click("next_frame");
  expect(slider().value).toBe("42");
  click("previous_frame");
  expect(slider().value).toBe("0");
  vi.useFakeTimers();
  click("play");
  act(() => vi.advanceTimersByTime(300));
  click("pause");
  const stopped = Number(slider().value);
  expect(stopped).toBeGreaterThan(0);
  act(() => vi.advanceTimersByTime(300));
  expect(Number(slider().value)).toBe(stopped);
  expect(saved()).toBe(scene);
});
