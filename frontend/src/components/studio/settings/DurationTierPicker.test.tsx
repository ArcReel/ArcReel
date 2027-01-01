import { useState } from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import "@/i18n";
import { DurationTierPicker } from "./DurationTierPicker";

describe("DurationTierPicker", () => {

  it("reports null and explains why while the custom value is not a positive whole number", () => {
    const onChange = vi.fn();
    function Harness() {
      const [value, setValue] = useState<number | null>(60);
      return <DurationTierPicker value={value} onChange={next => { setValue(next); onChange(next); }} />;
    }
    render(<Harness />);
    fireEvent.click(screen.getByRole("radio", { name: "自定义" }));
    expect(screen.getByRole("alert")).toHaveTextContent("目标总时长须为正整数秒");
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "2.5" } });
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(onChange.mock.calls).toEqual([[null], [null]]);
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "20" } });
    expect(onChange).toHaveBeenLastCalledWith(20);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
