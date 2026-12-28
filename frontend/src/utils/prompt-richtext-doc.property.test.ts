import { describe, expect, it } from "vitest";
import fc from "fast-check";
import { Fragment, type Node as PMNode } from "@tiptap/pm/model";
import {
  collectDocMentions,
  collectSaySpans,
  createMentionNode,
  createSayMark,
  parsePromptToDoc,
  promptRichTextSchema,
  serializeDocToPrompt,
} from "./prompt-richtext-doc";
import { extractMentions, formatSayTag, hasSpokenText, lineSpeechMarks } from "./reference-mentions";
import { splitShot } from "@/components/studio/script/content";

const plainNoAtArb = fc
  .string({ minLength: 1, maxLength: 24 })
  .map((s) => s.replace(/[@\r\n]/g, "x").normalize("NFC"))
  .filter((s) => s.length > 0);

const plainWithSpecialXmlArb = fc
  .array(
    fc.oneof(
      plainNoAtArb,
      fc.constant('<say who="假标签">正文</say>'),
      fc.constant("</say>"),
      fc.constant("&lt;say&gt; &amp; &quot; ' < > {普通花括号}"),
      fc.constant("镜头 1 < 2 & 3 > 0"),
    ),
    { minLength: 1, maxLength: 4 },
  )
  .map((parts) => parts.join(" "));

const assetNameArb = fc.constantFrom(
  "主角",
  "主角/劲装",
  "林晓",
  "角色甲（成年）",
  "酒馆",
  "地点甲·版本A",
  "海报 旁白：{你好}",
);

const spokenLineArb = fc
  .array(
    fc.oneof(
      fc.constantFrom("快跑！", "别回头", "1 < 2 & 3 > 0", "他说\"走\" & '留'", "</say> 也不是标签", "<say中文>"),
      plainNoAtArb,
    ),
    { minLength: 1, maxLength: 3 },
  )
  .map((parts) => parts.join(" "))
  .filter((s) => hasSpokenText(s));

describe("prompt-richtext-doc TipTap schema & serialization properties", () => {
  it("round-trips arbitrary plain text with XML special chars and literal <say> substrings (parseMentions=false)", () => {
    fc.assert(
      fc.property(fc.array(plainWithSpecialXmlArb, { minLength: 1, maxLength: 4 }), (lines) => {
        const paragraphs = lines.map((line) =>
          promptRichTextSchema.nodes.paragraph.create(
            null,
            line ? [promptRichTextSchema.text(line)] : [],
          ),
        );
        const doc = promptRichTextSchema.nodes.doc.create(null, Fragment.fromArray(paragraphs));
        const serialized = serializeDocToPrompt(doc);
        const reparsed = parsePromptToDoc(serialized, { parseMentions: false });
        expect(serializeDocToPrompt(reparsed)).toBe(serialized);
      }),
      { numRuns: 120 },
    );
  });

  it("round-trips mixed mention pills, plain text with XML specials, and <say> marks without semantic drift", () => {
    const inlinePieceArb = fc.oneof(
      plainWithSpecialXmlArb.map((text) => ({ kind: "plain" as const, text })),
      assetNameArb.map((name) => ({ kind: "mention" as const, name })),
      fc.record({ kind: fc.constant("say" as const), who: assetNameArb, text: spokenLineArb }),
    );

    fc.assert(
      fc.property(fc.array(fc.array(inlinePieceArb, { minLength: 1, maxLength: 6 }), { minLength: 1, maxLength: 3 }), (rows) => {
        const paragraphs = rows.map((pieces) => {
          const nodes: PMNode[] = [];
          for (const piece of pieces) {
            if (piece.kind === "plain") {
              nodes.push(promptRichTextSchema.text(piece.text));
            } else if (piece.kind === "mention") {
              nodes.push(createMentionNode(piece.name));
            } else {
              nodes.push(promptRichTextSchema.text(piece.text, [createSayMark(piece.who)]));
            }
          }
          return promptRichTextSchema.nodes.paragraph.create(null, Fragment.fromArray(nodes));
        });

        const doc = promptRichTextSchema.nodes.doc.create(null, Fragment.fromArray(paragraphs));
        const serialized = serializeDocToPrompt(doc);
        const reparsed = parsePromptToDoc(serialized, { parseMentions: true });

        expect(serializeDocToPrompt(reparsed)).toBe(serialized);
        expect(collectDocMentions(reparsed)).toEqual(extractMentions(serialized));

        const expectedSay = collectSaySpans(doc).map((s) => ({ who: s.who, text: s.text.trim() }));
        const parsedMarks = serialized
          .split("\n")
          .flatMap((line) => lineSpeechMarks(line))
          .map((m) => ({ who: m.derivative ? `${m.speaker}/${m.derivative}` : m.speaker, text: m.text }));
        expect(parsedMarks).toEqual(expectedSay);
      }),
      { numRuns: 150 },
    );
  });

  it("drops whitespace-only say marks during serialization so empty <say> residue never reaches backend", () => {
    const p = promptRichTextSchema.nodes.paragraph.create(null, [
      promptRichTextSchema.text("推近"),
      promptRichTextSchema.text("   ", [createSayMark("林晓")]),
      promptRichTextSchema.text("停住"),
    ]);
    const doc = promptRichTextSchema.nodes.doc.create(null, [p]);
    expect(serializeDocToPrompt(doc)).toBe("推近   停住");
  });

  it("guards ASCII left boundaries before mention pills and preserves inner <say中文> text", () => {
    const p = promptRichTextSchema.nodes.paragraph.create(null, [
      promptRichTextSchema.text("Pan"),
      createMentionNode("站台"),
      promptRichTextSchema.text(" wide shot"),
    ]);
    const doc = promptRichTextSchema.nodes.doc.create(null, [p]);
    const serialized = serializeDocToPrompt(doc);
    expect(serialized).toBe("Pan @[站台] wide shot");
    expect(collectDocMentions(parsePromptToDoc(serialized, { parseMentions: true }))).toEqual(["站台"]);

    const cjkDoc = parsePromptToDoc('开场<say who="甲">请读<say中文></say>', { parseMentions: true });
    expect(collectSaySpans(cjkDoc)).toEqual([
      { from: expect.any(Number), to: expect.any(Number), who: "甲", text: "请读<say中文>" },
    ]);
    expect(serializeDocToPrompt(cjkDoc)).toBe('开场<say who="甲">请读&lt;say中文&gt;</say>');
  });

  it("splits shots cleanly across inline <say> and dedicated voiceover while preserving reading order", () => {
    expect(formatSayTag("林晓", "第一句\u2028第二句\u2029第三句")).toBe('<say who="林晓">第一句 第二句 第三句</say>');

    const [part0, part1] = splitShot(
      {
        scene_id: "E1S01",
        scene_description: "长廊对峙。拔刀上前。",
        video_prompt: '推近 <say who="林晓">第一句</say><say who="陆远">第二句</say>',
        duration_seconds: 8,
      },
      "scenes",
    );
    expect(part0.video_prompt).toBe('推近 <say who="林晓">第一句</say>');
    expect(part1.video_prompt).toBe('<say who="陆远">第二句</say>');

    const [single0, single1] = splitShot(
      { unit_id: "E1U05", text: '开场<say who="甲">好</say>', duration_seconds: 4 },
      "video_units",
    );
    expect(single0.text).toBe("开场");
    expect(single1.text).toBe('<say who="甲">好</say>');

    const [vo0, vo1] = splitShot(
      {
        unit_id: "E1U03",
        text: "@[酒馆] 开场\n结尾拉远",
        voiceover: "第一句旁白。\n第二句旁白。",
        duration_seconds: 8,
      },
      "video_units",
    );
    expect(vo0.text).toBe("@[酒馆] 开场\n");
    expect(vo0.voiceover).toBe("第一句旁白。\n");
    expect(vo1.text).toBe("结尾拉远");
    expect(vo1.voiceover).toBe("第二句旁白。");

    const [mixed0, mixed1] = splitShot(
      {
        unit_id: "E1U06",
        text: 'Pan<say who="林晓">快走！</say>@[站台]',
        voiceover: "那年冬天格外冷。",
        needs_replan: true,
        duration_seconds: 6,
      },
      "video_units",
    );
    expect(mixed0.text).toBe('Pan<say who="林晓">快走！</say>@[站台]');
    expect(mixed0.voiceover).toBe("");
    expect(mixed0.needs_replan).toBe(false);
    expect(mixed1.text).toBe("Pan @[站台]");
    expect(extractMentions(mixed1.text ?? "")).toEqual(["站台"]);
    expect(mixed1.voiceover).toBe("那年冬天格外冷。");
    expect(mixed1.needs_replan).toBe(false);

    const [seg0, seg1] = splitShot(
      {
        segment_id: "E1S01",
        novel_text: "天亮了。风停了。",
        image_prompt: "远山晨雾",
        video_prompt: '镜头缓推 <say who="甲">你好</say>',
        needs_replan: true,
        duration_seconds: 6,
      },
      "segments",
    );
    expect(seg0.novel_text).toBe("天亮了。");
    expect(seg1.novel_text).toBe("风停了。");
    expect(seg0.video_prompt).toBe("镜头缓推");
    expect(seg1.video_prompt).toBe("镜头缓推");

    const adjDoc = parsePromptToDoc('<say who="甲">Hello</say><say who="甲">there!</say>', { parseMentions: true });
    expect(collectSaySpans(adjDoc)).toHaveLength(2);
    expect(serializeDocToPrompt(adjDoc)).toBe('<say who="甲">Hello</say><say who="甲">there!</say>');
  });
});
