import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { MediaScoreBadge } from "./MediaScoreBadge";

it("无评分时不占位，保留零分并说明置信度和音频覆盖情况", () => {
  const { container, rerender } = render(<MediaScoreBadge />);
  expect(container).toBeEmptyDOMElement();
  rerender(<MediaScoreBadge prefix="视频" evaluation={{ resource_type: "videos", version: 3, evaluation_state: "pending" }} />);
  expect(screen.getByRole("status")).toHaveTextContent("视频 评估中…");
  rerender(<MediaScoreBadge prefix="视频" evaluation={{
    score: 0, confidence: null, low_confidence: true, auto_selected: false, coverage: { speech_state: "unchecked" },
  }} />);
  expect(screen.getByText("视频 0分")).toHaveAttribute("title", expect.stringMatching(/辅助评分.*置信度低.*未核对音频/));
  expect(screen.queryByText("自动优选")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
