import { describe, it, expect } from "vitest";
import { isTerminalStatus } from "./task";

describe("isTerminalStatus", () => {
  it("distinguishes terminal states from queued and running", () => {
    expect(isTerminalStatus("succeeded")).toBe(true);
    expect(isTerminalStatus("failed")).toBe(true);
    expect(isTerminalStatus("cancelled")).toBe(true);
    expect(isTerminalStatus("queued")).toBe(false);
    expect(isTerminalStatus("running")).toBe(false);
  });
});
