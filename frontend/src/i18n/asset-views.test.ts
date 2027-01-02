import { expect, it } from "vitest";
import en from "./en/assets";
import zh from "./zh/assets";
import ru from "./ru/assets";
import vi from "./vi/assets";

function viewMessages(messages: Record<string, string>) {
  return Object.fromEntries(Object.entries(messages)
    .filter(([key]) => key.startsWith("views_"))
    .map(([key, text]) => [key, text.match(/{{[^}]+}}/g)?.sort() ?? []]));
}

it.each([["zh", zh], ["ru", ru], ["vi", vi]] as const)("keeps %s view labels and placeholders in sync", (_, messages) => {
  expect(viewMessages(messages)).toEqual(viewMessages(en));
});
