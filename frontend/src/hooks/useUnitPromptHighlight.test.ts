import { describe, it, expect } from "vitest";
import { tokenizePrompt, type MentionLookup, type Token } from "./useUnitPromptHighlight";
import { extractMentions } from "@/utils/reference-mentions";

const LOOKUP: MentionLookup = {
  主角: "character",
  张三: "character",
  "角色甲（成年）": "character",
  角色乙: "character",
  酒馆: "scene",
  地点甲·版本A: "scene",
  长剑: "prop",
  载具甲: "prop",
};

function kinds(tokens: Token[]): string[] {
  return tokens.map((t) => (t.kind === "mention" ? `mention:${t.assetKind}` : t.kind));
}

describe("tokenizePrompt", () => {

  it("normalizes padded wrapped names before lookup and token output", () => {
    const t = tokenizePrompt("@[ 主角 ] 入场", LOOKUP);
    const mention = t.find((x) => x.kind === "mention");
    expect(mention).toMatchObject({ assetKind: "character", name: "主角", text: "@[ 主角 ]" });
  });

  it("treats prefix-shaped text as plain description", () => {
    for (const src of ["镜头1：hello world", "Shot 1 (3s): hello world", "  镜头１：内景 @主角"]) {
      const t = tokenizePrompt(src, LOOKUP);
      expect(kinds(t).every((kind) => kind === "text" || kind.startsWith("mention:"))).toBe(true);
      expect(t.map((x) => x.text).join("")).toBe(src);
    }
  });

  it("splits plain text into text + mention tokens", () => {
    const t = tokenizePrompt("hello @主角 world", LOOKUP);
    expect(kinds(t)).toEqual(["text", "mention:character", "text"]);
  });

  it("resolves a mention typed in NFD against a lookup already normalized to NFC by the caller", () => {
    const nameNfc = "Hiếu".normalize("NFC");
    const nameNfd = "Hiếu".normalize("NFD");
    expect(nameNfc).not.toBe(nameNfd);
    const lookup: MentionLookup = { [nameNfc]: "character" };
    const t = tokenizePrompt(`@[${nameNfd}] 出场`, lookup);
    const mention = t.find((x) => x.kind === "mention");
    expect(mention?.assetKind).toBe("character");
  });
});

describe("unicode line boundaries", () => {
  const LS = "\u2028";

  it("splits on the same boundaries the backend does", () => {
    expect(extractMentions(`@酒馆 内景。${LS}@[张三]：{我来了}`)).toEqual(["酒馆"]);
    expect(extractMentions("@酒馆 内景。\u2029@[张三]：{我来了}")).toEqual(["酒馆"]);
    expect(extractMentions("@酒馆 内景。\x85@[张三]：{我来了}")).toEqual(["酒馆"]);
  });

  it("keeps tokenizePrompt output concatenable back to the source text", () => {
    const text = `@主角 在场。${LS}@[张三]：{我来了}\r\n结束`;
    expect(tokenizePrompt(text, LOOKUP).map((t) => t.text).join("")).toBe(text);
  });
});
