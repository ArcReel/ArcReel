import { describe, it, expect } from "vitest";
import {
  buildMentionLookup,
  characterReferenceForms,
  sceneReferenceForms,
  extractMentions,
  formatReferenceName,
  formatSayTag,
  humanizePromptText,
  lineSpeechMarks,
  normalizeAssetName,
  normalizePromptSource,
  splitScriptLines,
  splitDerivativeReference,
  splitSpeechLine,
  stripSpeechMarks,
} from "./reference-mentions";
import type { ProjectData } from "@/types";

function marks(line: string): [string, string][] {
  return lineSpeechMarks(line).map((mark) => [mark.speaker, mark.text]);
}

function mkProject(): Pick<ProjectData, "characters" | "scenes" | "props" | "products"> {
  return {
    characters: { 主角: { description: "" }, 张三: { description: "" }, "角色甲（成年）": { description: "" }, 角色乙: { description: "" } },
    scenes: { 酒馆: { description: "" }, "地点甲·版本A": { description: "" } },
    props: { 长剑: { description: "" }, 载具甲: { description: "" }, 道具甲: { description: "" } },
    products: { 水杯: { description: "", brand: "" } },
  };
}

it("resolves variants as scenes with their own sheet and keeps the base scene selectable", () => {
  const project = mkProject();
  project.scenes = {
    客厅: {
      description: "", scene_sheet: "day.png",
      derivatives: { 夜景: { description: "月光", scene_sheet: "night.png" }, 反打视角: { description: "从门口拍" } },
    },
  };
  expect(sceneReferenceForms(project.scenes).map(f => [f.name, f.asset.scene_sheet])).toEqual([
    ["客厅", "day.png"], ["客厅/夜景", "night.png"], ["客厅/反打视角", undefined],
  ]);
  const lookup = buildMentionLookup(project);
  expect(extractMentions("@[客厅/夜景] @[客厅/反打视角]").map(name => lookup[name])).toEqual(["scene", "scene"]);
  expect(lookup["客厅/未知"]).toBeUndefined();
});

describe("extractMentions", () => {
  it("returns unique mention names in first-occurrence order", () => {
    expect(extractMentions("@a @b @a @c")).toEqual(["a", "b", "c"]);
  });

  it("returns empty list when no mentions", () => {
    expect(extractMentions("plain text")).toEqual([]);
  });

  it("matches CJK characters and underscores", () => {
    expect(extractMentions("@主角 and @张_三")).toEqual(["主角", "张_三"]);
  });

  it("matches wrapped names containing punctuation and curly braces", () => {
    expect(extractMentions("@[角色甲（成年）] 接近 @[地点甲·版本A] 和 @[海报 旁白：{你好}]")).toEqual([
      "角色甲（成年）",
      "地点甲·版本A",
      "海报 旁白：{你好}",
    ]);
  });

  it("matches wrapped names adjacent to verbs", () => {
    expect(extractMentions("@[角色甲（成年）]引导@[角色乙]靠近@[载具甲]区域，使用@[道具甲]完成动作")).toEqual([
      "角色甲（成年）",
      "角色乙",
      "载具甲",
      "道具甲",
    ]);
  });

  it("rejects non-ascii bare mentions to stay aligned with backend", () => {
    expect(extractMentions("@éclair @한글 @张三 @abc_123")).toEqual(["张三", "abc_123"]);
  });

  it("rejects curly-brace wrapped mentions", () => {
    expect(extractMentions("@[角色甲（成年）] 与 @{道具甲}")).toEqual(["角色甲（成年）"]);
  });
});

describe("boundary normalization", () => {
  const nameNfc = "Hiếu".normalize("NFC");
  const nameNfd = "Hiếu".normalize("NFD");
  const BOM = "\uFEFF";

  it("strips control bytes, BOM, and normalizes line breaks and NFC at entry", () => {
    expect(normalizePromptSource(`${BOM}第一行\u001f\r\n第二行\u2028第三行\u0085`)).toBe("第一行\n第二行\n第三行\n");
    expect(extractMentions(`@[${nameNfd}] 登场`)).toEqual([nameNfc]);
    expect(extractMentions(`@[${nameNfc}] 与 @[${nameNfd}]`)).toEqual([nameNfc]);
    expect(extractMentions("@[ Hero ] 与 @[Hero] @Hero")).toEqual(["Hero"]);
    expect(extractMentions(`@[张${BOM}三] 抬眼`)).toEqual(["张三"]);
    expect(normalizeAssetName("\u001c\u3000Hero\u00a0\uFEFF")).toBe("Hero");
  });

  it("reads inline <say> marks across BOM, NFD, and XML entities", () => {
    expect(marks(`${BOM}<say who="张${BOM}三">我${BOM}来了</say>`)).toEqual([["张三", "我来了"]]);
    expect(marks(`<say who="${nameNfd}">我来了 &amp; 坐下</say>`)).toEqual([[nameNfc, "我来了 & 坐下"]]);
  });

  it("resolves a BOM-laced mention against the registered bucket", () => {
    const lookup = buildMentionLookup(mkProject());
    expect(extractMentions(`@[张${BOM}三] 抬眼`).map((name) => lookup[name])).toEqual(["character"]);
  });
});

describe("buildMentionLookup", () => {
  it("normalizes keys and resolves cross-bucket duplicates by stable priority", () => {
    const lookup = buildMentionLookup({
      characters: Object.fromEntries([[" café ", {}], ["__proto__", {}]]),
      scenes: { "cafe\u0301": {} },
      props: { toString: {} },
      products: { Product: {} },
    } as never);

    expect(Object.getPrototypeOf(lookup)).toBeNull();
    expect(lookup["café"]).toBe("character");
    expect(lookup.__proto__).toBe("character");
    expect(lookup.toString).toBe("prop");
    expect(lookup.Product).toBe("product");
  });

  it("gives products priority when a name is present in another bucket", () => {
    const lookup = buildMentionLookup({
      characters: { Shared: {} },
      scenes: {},
      props: {},
      products: { Shared: {} },
    } as never);

    expect(lookup.Shared).toBe("product");
  });
});

describe("MENTION_RE prefix boundary", () => {
  it("ignores email-like prefix", () => {
    expect(extractMentions("contact a@张三")).toEqual([]);
    expect(extractMentions("test@domain.com")).toEqual([]);
    expect(extractMentions("alice@example.com 和 bob@foo.io")).toEqual([]);
    expect(extractMentions("room9@张三")).toEqual([]);
    expect(extractMentions("user123@李四")).toEqual([]);
  });

  it("accepts Chinese, whitespace, line-start, and punctuation prefixes", () => {
    expect(extractMentions("你好@张三")).toEqual(["张三"]);
    expect(extractMentions("（对面）@李四")).toEqual(["李四"]);
    expect(extractMentions("@张三")).toEqual(["张三"]);
    expect(extractMentions("之后 @张三")).toEqual(["张三"]);
    expect(extractMentions("Shot 1 (3s):\n@张三")).toEqual(["张三"]);
    expect(extractMentions("contact a@张三 then @李四 shows up")).toEqual(["李四"]);
    expect(extractMentions("prefix_@张三")).toEqual([]);
  });
});

describe("inline <say> speech marks", () => {
  it("parses <say> inline speech and treats curly braces as ordinary text", () => {
    expect(marks('中景，@[张三] 笑着，<say who="张三">我来了</say> 说完转身')).toEqual([["张三", "我来了"]]);
    expect(marks('<say who="张三">你来了</say><say who="李四">我来了</say>')).toEqual([
      ["张三", "你来了"],
      ["李四", "我来了"],
    ]);
    expect(marks("{普通花括号不是台词}")).toEqual([]);
    expect(marks("@[张三]：{旧花括号不是运行时台词}")).toEqual([]);
    expect(marks('<say who="">空说话人</say>')).toEqual([]);
    expect(marks('<say who="张三">   </say>')).toEqual([]);
  });

  it("splits a line losslessly and strips <say> marks cleanly", () => {
    const line = '@[张三] 推门。<say who="张三">我来了</say>屋里安静。';
    const joined = splitSpeechLine(line)
      .map((part) => (typeof part === "string" ? part : part.raw))
      .join("");
    expect(joined).toBe(line);
    expect(stripSpeechMarks(line)).toBe("@[张三] 推门。屋里安静。");
  });

  it("keeps <say> speaker slots out of visual reference mention extraction", () => {
    expect(extractMentions('@酒馆 内景。\n<say who="张三">我来了</say>')).toEqual(["酒馆"]);
    expect(extractMentions('0<say who="主角">!</say>@[主角]')).toEqual(["主角"]);
    expect(
      humanizePromptText('@[站台] 雨丝斜落 @[林晓/劲装] 喊道<say who="林晓/劲装">快上车</say>，<say who="陆远">别等我</say>'),
    ).toBe("@站台 雨丝斜落 @林晓 / 劲装 喊道 林晓：“快上车”，陆远：“别等我”");
  });

  it("collapses line breaks inside formatSayTag", () => {
    expect(formatSayTag("林晓", "第一句\u2028第二句\n第三句")).toBe('<say who="林晓">第一句 第二句 第三句</say>');
  });
});

describe("splitScriptLines", () => {
  it.each([
    ["", []],
    ["a", ["a"]],
    ["a\n", ["a"]],
    ["a\n\n", ["a", ""]],
    ["a\n\nb", ["a", "", "b"]],
    ["\n", [""]],
    ["中景\r\n", ["中景"]],
    ["中景\u2028", ["中景"]],
  ])("splits %j matching Python split_prompt_lines", (input, expected) => {
    expect(splitScriptLines(input)).toEqual(expected);
  });
});

describe("@[角色/衍生]", () => {
  const project = {
    characters: { 阿岚: { derivatives: { 战斗装: {}, 便装: {} } }, 青禾: {} },
    scenes: { 茶楼: {} },
    props: {},
    products: {},
  } as never;

  it("splits a reference name into base and derivative", () => {
    expect(splitDerivativeReference("阿岚")).toEqual(["阿岚", ""]);
    expect(splitDerivativeReference("阿岚/战斗装")).toEqual(["阿岚", "战斗装"]);
  });

  it("registers every derivative under the character namespace", () => {
    const lookup = buildMentionLookup(project);
    expect(lookup["阿岚/战斗装"]).toBe("character");
    expect(lookup["阿岚"]).toBe("character");
    expect(Object.hasOwn(lookup, "阿岚/夜行衣")).toBe(false);
    expect(Object.hasOwn(lookup, "青禾/战斗装")).toBe(false);
  });

  it("normalizes <say> speaker slot to base character without look suffix", () => {
    expect(lineSpeechMarks('<say who="阿岚/战斗装">我来了 &amp; 拔刀</say>')).toEqual([
      {
        speaker: "阿岚",
        text: "我来了 & 拔刀",
        raw: '<say who="阿岚/战斗装">我来了 &amp; 拔刀</say>',
      },
    ]);
    expect(marks('<say who="/战斗装">我来了</say>')).toEqual([]);
    expect(extractMentions('<say who="阿岚/战斗装">我来了</say>')).toEqual([]);
    expect(extractMentions("@[阿岚/战斗装] 推门")).toEqual(["阿岚/战斗装"]);
  });

  it("lists every form with ontology first and formats display separator", () => {
    const characters = {
      阿岚: { description: "", derivatives: { 战斗装: { description: "" }, 便装: { description: "" } } },
      青禾: { description: "" },
    };
    expect(characterReferenceForms(characters).map((form) => form.name)).toEqual([
      "阿岚",
      "阿岚/战斗装",
      "阿岚/便装",
      "青禾",
    ]);
    expect(formatReferenceName("阿岚/战斗装")).toBe("阿岚 / 战斗装");
    expect(formatReferenceName("阿岚")).toBe("阿岚");
  });
});
