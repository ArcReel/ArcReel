import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { MediaDecisionActions } from "./MediaDecisionActions";

it("offers review, keep and regeneration in that order and preserves the primary action without a notice", () => {
  const primary = <button>重新生成 · ¥1</button>;
  const view = render(
    <MediaDecisionActions notice={<button>查看改动</button>} freeAction={<button>沿用旧图</button>}>
      {primary}
    </MediaDecisionActions>,
  );
  expect(screen.getAllByRole("button").map(button => button.textContent)).toEqual(["查看改动", "沿用旧图", "重新生成 · ¥1"]);
  view.rerender(<MediaDecisionActions>{primary}</MediaDecisionActions>);
  expect(screen.getByRole("button")).toHaveTextContent("重新生成 · ¥1");
});
