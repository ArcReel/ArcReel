import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { InputGroup, InputGroupAddon, InputGroupTextarea } from "./input-group";

it("focuses the textarea when clicking the addon outside its buttons", () => {
  render(
    <InputGroup>
      <InputGroupTextarea />
      <InputGroupAddon align="block-end">
        <button type="button">Attach</button>
        <span>Message</span>
      </InputGroupAddon>
    </InputGroup>,
  );
  const textarea = screen.getByRole("textbox");
  fireEvent.click(screen.getByRole("button"));
  expect(textarea).not.toHaveFocus();
  fireEvent.click(screen.getByText("Message"));
  expect(textarea).toHaveFocus();
});
