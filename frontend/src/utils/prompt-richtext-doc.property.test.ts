import { describe, expect, it } from "vitest";
import fc from "fast-check";
import { Fragment, type Node as PMNode } from "prosemirror-model";
import {
  collectDocMentions,
  collectSaySpans,
  createMentionNode,
  createSayMark,
  extractLegacyVoiceoverFromPrompt,
  parsePromptToDoc,
  promptRichTextSchema,
  serializeDocToPrompt,
} from "./prompt-richtext-doc";
import { extractMentions, hasSpokenText, lineSpeechMarks } from "./reference-mentions";

const plainNoAtArb = fc
  .string({ minLength: 1, maxLength: 24 })
  .map((s) => s.replace(/[@\r\n{}]/g, "x").normalize("NFC"))
  .filter((s) => s.length > 0);

const plainWithSpecialXmlArb = fc
  .array(
    fc.oneof(
      plainNoAtArb,
      fc.constant("<say who=\"假标签\">正文</say>"),
      fc.constant("</say>"),
      fc.constant("&lt;say&gt; &amp; &quot; ' < >"),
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
  "磁吸支架 Pro",
);

const spokenLineArb = fc
  .array(
    fc.oneof(
      fc.constantFrom("快跑！", "别回头", "1 < 2 & 3 > 0", "他说\"走\" & '留'", "</say> 也不是标签", "&lt;原样实体&gt;"),
      plainNoAtArb,
    ),
    { minLength: 1, maxLength: 3 },
  )
  .map((parts) => parts.join(" "))
  .filter((s) => s.trim().length > 0);

describe("prompt-richtext-doc property and legacy tests", () => {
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
        expect(reparsed.toJSON()).toEqual(doc.toJSON());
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
          for (const [idx, piece] of pieces.entries()) {
            const prev = idx > 0 ? pieces[idx - 1] : null;
            if (prev?.kind === "say" && piece.kind === "say" && prev.who === piece.who) {
              nodes.push(promptRichTextSchema.text("，"));
            }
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

        const expectedSay = collectSaySpans(doc).map((s) => ({ who: s.who, text: s.text }));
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

  it("parses legacy @[角色]：{台词} into say marks and upgrades cleanly on serialize", () => {
    const doc = parsePromptToDoc("@[酒馆]里，@[主角/劲装]：{到家了}", { parseMentions: true });
    expect(collectDocMentions(doc)).toEqual(["酒馆"]);
    const spans = collectSaySpans(doc);
    expect(spans).toEqual([{ from: expect.any(Number), to: expect.any(Number), who: "主角/劲装", text: "到家了" }]);
    expect(serializeDocToPrompt(doc)).toBe('@[酒馆]里，<say who="主角/劲装">到家了</say>');
  });

  it("preserves legacy bare {旁白} untouched until explicitly extracted to dedicated voiceover field", () => {
    const raw = "@[酒馆]外雨声渐紧。\n旁白：{那年冬天格外漫长。}";
    const doc = parsePromptToDoc(raw, { parseMentions: true });
    expect(serializeDocToPrompt(doc)).toBe(raw);
    expect(extractLegacyVoiceoverFromPrompt(raw)).toEqual({
      cleanedPrompt: "@[酒馆]外雨声渐紧。",
      voiceover: "那年冬天格外漫长。",
    });
    expect(extractLegacyVoiceoverFromPrompt("@[酒馆] 内景。旁白：{那年冬天}")).toEqual({
      cleanedPrompt: "@[酒馆] 内景。",
      voiceover: "那年冬天",
    });
    expect(extractLegacyVoiceoverFromPrompt("内景，旁白：{那年}，他进门")).toEqual({
      cleanedPrompt: "内景，他进门",
      voiceover: "那年",
    });
    const r1 = serializeDocToPrompt(parsePromptToDoc("旁白：{AT&amp;T}", { parseMentions: true }));
    const r2 = serializeDocToPrompt(parsePromptToDoc(r1, { parseMentions: true }));
    expect(r1).toBe("旁白：{AT&T}");
    expect(r2).toBe("旁白：{AT&T}");
    const e1 = serializeDocToPrompt(parsePromptToDoc("旁白：{AT&amp;amp;T}", { parseMentions: true }));
    const e2 = serializeDocToPrompt(parsePromptToDoc(e1, { parseMentions: true }));
    expect(e1).toBe("旁白：{AT&amp;amp;T}");
    expect(e2).toBe("旁白：{AT&amp;amp;T}");
    const sayLiteral = serializeDocToPrompt(parsePromptToDoc("旁白：{请读 <say>}", { parseMentions: true }));
    expect(sayLiteral).toBe("旁白：{请读 &lt;say>}");
    expect(extractLegacyVoiceoverFromPrompt(sayLiteral)).toEqual({
      cleanedPrompt: "",
      voiceover: "请读 <say>",
    });
    const asciiBeforeMention = "Pan{解说}@[海报 旁白：{你好}]";
    const extractedAscii = extractLegacyVoiceoverFromPrompt(asciiBeforeMention);
    expect(extractedAscii).toEqual({
      cleanedPrompt: "Pan @[海报 旁白：{你好}]",
      voiceover: "解说",
    });
    expect(extractMentions(extractedAscii!.cleanedPrompt)).toEqual(extractMentions(asciiBeforeMention));
    expect(lineSpeechMarks(extractedAscii!.cleanedPrompt)).toEqual([]);

    const unicodeSeparated = "开场{第一句}@[酒馆]\u2028{第二句}";
    expect(extractLegacyVoiceoverFromPrompt(unicodeSeparated)).toEqual({
      cleanedPrompt: "开场@[酒馆]",
      voiceover: "第一句\n第二句",
    });
    const unicodeDoc = parsePromptToDoc(unicodeSeparated, { parseMentions: true });
    expect(collectDocMentions(unicodeDoc)).toEqual(["酒馆"]);
    expect(collectSaySpans(unicodeDoc)).toEqual([]);

    const unitSepSay = '开场<say\u001fwho\u001f=\u001f"甲"\u001f>好</say\u001f>';
    const unitSepDoc = parsePromptToDoc(unitSepSay, { parseMentions: true });
    expect(collectSaySpans(unitSepDoc)).toEqual([{ from: expect.any(Number), to: expect.any(Number), who: "甲", text: "好" }]);
    expect(serializeDocToPrompt(unitSepDoc)).toBe('开场<say who="甲">好</say>');

    const cjkInnerTag = '开场<say who="甲">请读<say中文></say>';
    const cjkDoc = parsePromptToDoc(cjkInnerTag, { parseMentions: true });
    expect(collectSaySpans(cjkDoc)).toEqual([
      { from: expect.any(Number), to: expect.any(Number), who: "甲", text: "请读<say中文>" },
    ]);
    expect(serializeDocToPrompt(cjkDoc)).toBe('开场<say who="甲">请读&lt;say中文&gt;</say>');
  });

  it("guards ASCII left boundaries before mention pills so Pan + @[站台] never degrades into plain text", () => {
    const p = promptRichTextSchema.nodes.paragraph.create(null, [
      promptRichTextSchema.text("Pan"),
      promptRichTextSchema.nodes.mention.create({ name: "站台", raw: "@[站台]" }),
      promptRichTextSchema.text(" wide shot"),
    ]);
    const doc = promptRichTextSchema.nodes.doc.create(null, [p]);
    const serialized = serializeDocToPrompt(doc);
    expect(serialized).toBe("Pan @[站台] wide shot");
    expect(collectDocMentions(parsePromptToDoc(serialized, { parseMentions: true }))).toEqual(["站台"]);
  });

  it("collapses Unicode line separators in formatSayTag and splits coexisting inline say + legacy utterances without duplication", async () => {
    const { formatSayTag } = await import("./reference-mentions");
    const { splitShot } = await import("@/components/studio/script/content");
    const tag = formatSayTag("林晓", "第一句\u2028第二句\u2029第三句");
    expect(tag).toBe('<say who="林晓">第一句 第二句 第三句</say>');

    const [part0, part1] = splitShot(
      {
        scene_id: "E1S01",
        scene_description: "长廊对峙",
        video_prompt: '推近 <say who="林晓">第一句</say><say who="陆远">第二句</say>',
        utterances: [
          { kind: "dialogue", speaker: "沈青", text: "旧第一句" },
          { kind: "dialogue", speaker: "沈青", text: "旧第二句" },
        ],
        duration_seconds: 8,
      },
      "scenes",
    );
    expect(part0.video_prompt).toBe('推近 <say who="林晓">第一句</say>');
    expect(part1.video_prompt).toBe('<say who="陆远">第二句</say>');
    expect(part0.utterances).toEqual([]);
    expect(part1.utterances).toEqual([
      { kind: "dialogue", speaker: "沈青", text: "旧第一句" },
      { kind: "dialogue", speaker: "沈青", text: "旧第二句" },
    ]);

    const [trail0, trail1] = splitShot(
      {
        unit_id: "E1U04",
        text: "开场{第一句}\u2028结尾{第二句}\u2028\u2028",
        duration_seconds: 8,
      },
      "video_units",
    );
    expect(trail0.text).toBe("开场{第一句}\n");
    expect(trail1.text?.trim()).toBe("结尾{第二句}");

    for (const singleCharPrompt of ['开场<say who="甲">好</say>', "开场{好}", "开场@[甲]：{好}", "开场。旁白：{好}\u2028"]) {
      const [s0, s1] = splitShot({ unit_id: "E1U05", text: singleCharPrompt, duration_seconds: 4 }, "video_units");
      expect(s0.text?.trim()).toBeTruthy();
      expect(s1.text?.trim()).toBeTruthy();
    }

    for (const trailingWsText of ["好\n", "😀\u2028", "好\u0085"]) {
      const [u0, u1] = splitShot(
        {
          scene_id: "E1S05",
          scene_description: "对视",
          image_prompt: "近景",
          video_prompt: "镜头微推",
          utterances: [{ kind: "dialogue", speaker: "甲", text: trailingWsText }],
          duration_seconds: 4,
        },
        "scenes",
      );
      expect(u0.utterances).toEqual([{ kind: "dialogue", speaker: "甲", text: trailingWsText }]);
      expect(u1.utterances).toEqual([]);
    }

    for (const novel of ["第一句。\n", "第一句。\u001c", "\u0085好呀"]) {
      const [seg0, seg1] = splitShot(
        {
          segment_id: "E1S06",
          novel_text: novel,
          image_prompt: "远景",
          video_prompt: "推近",
          duration_seconds: 4,
        },
        "segments",
      );
      expect(hasSpokenText(seg0.novel_text ?? "")).toBe(true);
      expect(hasSpokenText(seg1.novel_text ?? "")).toBe(true);
      expect(`${seg0.novel_text}${seg1.novel_text}`).toBe(novel);
    }

    const [brace0, brace1] = splitShot(
      {
        unit_id: "E1U01",
        text: "@[林{晓}]：{早上好}",
        duration_seconds: 6,
      },
      "video_units",
    );
    expect(brace0.text).toBe("@[林{晓}]：{早上}");
    expect(brace1.text).toBe("@[林{晓}]：{好}");

    const [dup0, dup1] = splitShot(
      {
        unit_id: "E1U02",
        text: "@[海报 旁白：{你好}] 旁白：{你好}",
        duration_seconds: 6,
      },
      "video_units",
    );
    expect(dup0.text).toBe("@[海报 旁白：{你好}] 旁白：{你}");
    expect(dup1.text).toBe("{好}");

    const [vo0, vo1] = splitShot(
      {
        unit_id: "E1U03",
        text: "开场{第一句}@[酒馆]\n结尾{第二句}",
        voiceover: "第三句\n第四句",
        duration_seconds: 8,
      },
      "video_units",
    );
    expect(vo0.text).toBe("开场{第一句}@[酒馆]\n");
    expect(vo0.voiceover).toBe("");
    expect(vo1.text).toBe("结尾{第二句}");
    expect(vo1.voiceover).toBe("第三句\n第四句");
  });
});
