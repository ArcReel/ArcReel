import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import "@/i18n";
import { SpeechRateField } from "./SpeechRateField";
import { isValidSpeechRate } from "./model/speech-rate";

describe("SpeechRateField", () => {

  it("reports empty input as cleared (null), not 0", () => {
    const onChange = vi.fn();
    render(<SpeechRateField value={6} onChange={onChange} />);
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "" } });
    expect(onChange).toHaveBeenCalledWith(null);
  });

  it("flags out-of-range values inline", () => {
    const { rerender } = render(<SpeechRateField value={6} onChange={() => {}} />);
    expect(screen.getByRole("spinbutton")).not.toHaveAttribute("aria-invalid");

    rerender(<SpeechRateField value={25} onChange={() => {}} />);
    expect(screen.getByRole("spinbutton")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toBeInTheDocument();
  });

  it("accepts the whole range 0 < x <= 20, empty included", () => {
    expect(isValidSpeechRate(null)).toBe(true);
    expect(isValidSpeechRate(20)).toBe(true);
    expect(isValidSpeechRate(0.1)).toBe(true);
    expect(isValidSpeechRate(0)).toBe(false);
    expect(isValidSpeechRate(-1)).toBe(false);
    expect(isValidSpeechRate(20.5)).toBe(false);
  });

  it("rejects rates below the lower bound", () => {
    expect(isValidSpeechRate(0.001)).toBe(true);
    expect(isValidSpeechRate(0.0009)).toBe(false);
    expect(isValidSpeechRate(1e-308)).toBe(false);
    expect(isValidSpeechRate(5e-324)).toBe(false);
  });
});
