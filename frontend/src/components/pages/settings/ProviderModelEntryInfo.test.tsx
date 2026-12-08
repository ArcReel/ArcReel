import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import type { ProviderModelEntryInfo } from "@/types";
import { FactField } from "./ProviderModelEntryInfo";
import { providerNames } from "./providerModelEntry";

describe("FactField", () => {
  it("stops blocking the save once the value is replaced from outside and the editor remounts", () => {
    const onValidityChange = vi.fn();
    const field = (value: number[]) => (
      <FactField
        dimension="durations"
        value={value}
        resolutions={[]}
        onChange={vi.fn()}
        validityKey="entry:durations"
        onValidityChange={onValidityChange}
        official={null}
      />
    );
    const { rerender } = render(field([4, 8]));
    fireEvent.change(screen.getByRole("textbox", { name: "「可选时长」的值" }), { target: { value: "8-4" } });
    expect(onValidityChange).toHaveBeenLastCalledWith("entry:durations", false);

    rerender(field([5, 10]));

    expect(onValidityChange).toHaveBeenLastCalledWith("entry:durations", true);
    expect(screen.getByRole("textbox", { name: "「可选时长」的值" })).toHaveValue("5, 10");
  });
});

describe("providerNames", () => {
  it("joins multiple shared providers in Chinese without leaking the empty separator key", () => {
    const entry: ProviderModelEntryInfo = {
      maker: "openai",
      name: "gpt-5",
      media_type: "text",
      display_name: "GPT-5",
      aliases: [],
      discontinued: false,
      context_length: null,
      facts: {},
      price: null,
      source: "official",
      official: null,
      shared_with: [
        { provider_id: "p1", display_name: "OpenAI" },
        { provider_id: "p2", display_name: "OpenRouter" },
      ],
    };

    expect(providerNames(i18n.getFixedT("zh", "dashboard"), entry)).toBe("「OpenAI」「OpenRouter」");
  });
});
