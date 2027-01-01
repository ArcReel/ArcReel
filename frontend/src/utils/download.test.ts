import { describe, expect, it, vi } from "vitest";
import { downloadBlob } from "./download";

describe("downloadBlob", () => {
  it("defers URL revocation until the browser has started consuming the download", async () => {
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn(() => "blob:download"),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn(),
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this).toBeInTheDocument();
      expect(this.href).toBe("blob:download");
      expect(this.download).toBe("presentation.zip");
    });

    vi.useFakeTimers();
    try {
      downloadBlob(new Blob(["zip"]), "presentation.zip");

      expect(click).toHaveBeenCalledOnce();
      expect(URL.revokeObjectURL).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(0);
      expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:download");
    } finally {
      click.mockRestore();
      vi.useRealTimers();
    }
  });
});
