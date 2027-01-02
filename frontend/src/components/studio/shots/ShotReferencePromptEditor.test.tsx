import { MentionPicker } from "./ShotMentionPicker";
import { RichPromptEditor } from "./RichPromptEditor";
import { useState } from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ShotReferencePromptEditor } from "./ShotReferencePromptEditor";
import { useProjectsStore } from "@/stores/projects-store";
import type { ProjectData } from "@/types";
import type { ReferenceVideoUnit } from "@/types/generation/reference-video";

function mkUnit(overrides: Partial<ReferenceVideoUnit> = {}): ReferenceVideoUnit {
  return {
    unit_id: "E1U1",
    text: "hi",
    duration_seconds: 3,
    note: null,
    generated_assets: {
      storyboard_image: null,
      storyboard_last_image: null,
      grid_id: null,
      grid_cell_index: null,
      video_clip: null,
      video_uri: null,
      status: "pending",
      video_generated_at: null,
    },
    ...overrides,
  };
}

// 父组件把 prompt 当作受控值传入；用一个轻量 wrapper 在测试中模拟 lifted 状态，
// 这样 userEvent.type 产生的连续击键能在 textarea 上累计。否则 `value` prop 固定，
// 每次 keystroke 都会被 React 回退到初值，`user.type` 的断言就不成立。
function ControlledCard({
  unit,
  initial,
  onChange,
}: {
  unit: ReferenceVideoUnit;
  initial?: string;
  onChange?: (next: string) => void;
}) {
  const [val, setVal] = useState(initial ?? unit.text);
  return (
    <ShotReferencePromptEditor
      unit={unit}
      projectName="proj"
      episode={1}
      value={val}
      onChange={(next) => {
        setVal(next);
        onChange?.(next);
      }}
    />
  );
}

const PROJECT: ProjectData = {
  title: "p",
  content_mode: "narration",
  style: "",
  episodes: [],
  characters: { 主角: { description: "" }, 张三: { description: "" }, "角色甲（成年）": { description: "" } },
  scenes: { 酒馆: { description: "" }, "地点甲·版本A": { description: "" } },
  props: { 长剑: { description: "" } },
};

beforeEach(() => {
  useProjectsStore.setState({ currentProjectName: "proj", currentProjectData: PROJECT, assetFingerprints: {} });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ShotReferencePromptEditor", () => {

  it("inserts a scene variant verbatim and previews its sheet without offering dialogue", async () => {
    useProjectsStore.setState({ currentProjectData: {
      ...PROJECT, scenes: { 客厅: { description: "", scene_sheet: "day.png", derivatives: {
        夜景: { description: "月光", scene_sheet: "night.png" },
      } } },
    } });
    const onChange = vi.fn();
    render(<ControlledCard unit={mkUnit({ text: "" })} onChange={onChange} />);
    await userEvent.type(screen.getByRole("combobox"), "@夜景");
    const option = await screen.findByRole("option", { name: "夜景 · 客厅" });
    expect(within(option).queryByText("变体")).not.toBeInTheDocument();
    expect(screen.queryByTestId("picker-say-客厅/夜景")).not.toBeInTheDocument();
    fireEvent.click(option);
    expect(onChange.mock.calls.at(-1)![0]).toBe("@[客厅/夜景] ");
    const strip = within(screen.getByRole("region", { name: "当前参考图" }));
    expect(strip.getByRole("listitem")).toHaveTextContent("夜景");
    await userEvent.click(strip.getByRole("button", { name: /查看.*大图/ }));
    expect(within(await screen.findByRole("dialog")).getByRole("img")).toHaveAttribute("src", "/api/v1/files/proj/night.png");
  });

  it("offers each character form and inserts the derivative reference verbatim", async () => {
    useProjectsStore.setState({
      currentProjectName: "proj",
      currentProjectData: {
        ...PROJECT,
        characters: {
          ...PROJECT.characters,
          主角: { description: "", derivatives: { 劲装: { description: "换上黑色劲装" } } },
        },
      },
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<ControlledCard unit={mkUnit({ text: "" })} onChange={onChange} />);
    const ta = screen.getByRole("combobox");
    await user.clear(ta);
    await user.type(ta, "@劲装");
    fireEvent.click(await screen.findByRole("option", { name: "劲装 · 主角" }));
    expect(onChange.mock.calls.at(-1)![0]).toMatch(/@\[主角\/劲装\]\s$/);

    await user.type(ta, "@劲装", { skipClick: true });
    fireEvent.click(await screen.findByTestId("picker-say-主角/劲装"));
    expect(onChange.mock.calls.at(-1)![0]).toBe('@[主角/劲装] <say who="主角">台词</say>');
    fireEvent.click(screen.getByTestId("say-speaker-badge"));
    expect(screen.getByTestId("speaker-option-主角")).toBeInTheDocument();
    expect(screen.queryByTestId("speaker-option-主角/劲装")).not.toBeInTheDocument();
  });

  it("first Backspace next to a mention selects it; second deletes the whole chip", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    const unit = mkUnit({ text: "hi @主角" });
    render(<ControlledCard unit={unit} onChange={onChange} />);
    const editor = screen.getByRole("combobox");
    const pill = screen.getByTestId("mention-pill-主角");
    expect(pill).toHaveTextContent("@主角");

    editor.focus();

    await user.keyboard("{Backspace}");
    expect(screen.getByTestId("mention-pill-主角")).toHaveClass("ProseMirror-selectednode");
    expect(onChange).not.toHaveBeenCalled();

    await user.keyboard("{Backspace}");
    expect(screen.queryByTestId("mention-pill-主角")).not.toBeInTheDocument();
    expect(onChange.mock.calls.at(-1)?.[0]).toBe("hi ");
  });

  it("inserts inline <say> speech via @ picker '说台词', switches speaker via badge, and unwraps cleanly", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<ControlledCard unit={mkUnit({ text: "" })} onChange={onChange} />);
    const editor = screen.getByRole("combobox");
    await user.type(editor, "@张");
    const sayButton = await screen.findByTestId("picker-say-张三");
    fireEvent.click(sayButton);

    expect(onChange.mock.calls.at(-1)?.[0]).toBe('<say who="张三">台词</say>');
    expect(screen.queryByRole("region", { name: "当前参考图" })).not.toBeInTheDocument();
    expect(screen.getByTestId("offscreen-voices-badge")).toHaveTextContent("画外音色 · 张三");

    const badge = screen.getByTestId("say-speaker-badge");
    expect(badge).toHaveTextContent("张三");
    fireEvent.click(badge);
    fireEvent.click(await screen.findByTestId("speaker-option-主角"));
    expect(onChange.mock.calls.at(-1)?.[0]).toBe('<say who="主角">台词</say>');

    fireEvent.click(screen.getByTestId("say-speaker-badge"));
    fireEvent.click(await screen.findByTestId("rich-prompt-unwrap-say"));
    expect(onChange.mock.calls.at(-1)?.[0]).toBe("台词");
    expect(screen.queryByTestId("say-speaker-badge")).not.toBeInTheDocument();
  });

  it("replaces a mixed camera + <say> selection with plain camera text instead of wrapping in <say>", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ControlledCard
        unit={mkUnit({ text: '镜头缓推，<say who="张三">快走</say>' })}
        onChange={onChange}
      />,
    );
    const editor = screen.getByRole("combobox");
    await user.click(editor);
    const range = document.createRange();
    range.selectNodeContents(editor);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
    await user.keyboard("镜头拉远");
    expect(onChange.mock.calls.at(-1)?.[0]).toBe("镜头拉远");
  });

  it("clears say mark when replacing a mixed range spanning two same-speaker say marks and plain text", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ControlledCard
        unit={mkUnit({ text: '<say who="张三">快走</say>镜头<say who="张三">慢走</say>' })}
        onChange={onChange}
      />,
    );
    const editor = screen.getByRole("combobox");
    await user.click(editor);
    const textNodes: Text[] = [];
    const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT);
    let current = walker.nextNode();
    while (current) {
      if ((current.textContent ?? "").length > 0 && !current.parentElement?.closest("[data-testid='say-speaker-badge']")) {
        textNodes.push(current as Text);
      }
      current = walker.nextNode();
    }
    const range = document.createRange();
    range.setStart(textNodes[0], 1);
    range.setEnd(textNodes[2], 1);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
    await user.keyboard("拉远");
    expect(onChange.mock.calls.at(-1)?.[0]).toBe('<say who="张三">快</say>拉远<say who="张三">走</say>');
  });

  it("preserves say marks and emits no change when IME composition starts on a mixed selection and is canceled", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ControlledCard
        unit={mkUnit({ text: '镜头缓推，<say who="张三">快走</say>' })}
        onChange={onChange}
      />,
    );
    const editor = screen.getByRole("combobox");
    await user.click(editor);
    const range = document.createRange();
    range.selectNodeContents(editor);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
    onChange.mockClear();

    fireEvent.compositionStart(editor);
    fireEvent.compositionEnd(editor, { data: "" });

    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByTestId("say-speaker-badge")).toHaveTextContent("张三");
  });
});

describe("ShotReferencePromptEditor current reference images strip", () => {

  it("derives deduplicated 图 1 / 图 2 references in first visual mention order, excluding speaker-only mentions", async () => {
    const user = userEvent.setup();
    useProjectsStore.setState({
      currentProjectName: "proj",
      currentProjectData: {
        ...PROJECT,
        characters: {
          主角: { description: "黑衣侠客", character_sheet: "characters/主角.png" },
          张三: { description: "无图角色" },
        },
        scenes: {
          酒馆: { description: "昏暗酒馆", scene_sheet: "scenes/酒馆.png" },
        },
      },
      assetFingerprints: { "characters/主角.png": 12, "scenes/酒馆.png": 34 },
    });

    render(
      <ControlledCard
        unit={mkUnit({
          text: '@[酒馆]里，<say who="张三">来了</say> @[主角]拔剑，再次望向@[酒馆]，身旁是@[张三]和@[路人]。',
        })}
      />,
    );

    const strip = screen.getByRole("region", { name: "当前参考图" });
    const items = within(strip).getAllByRole("listitem");
    expect(items).toHaveLength(4);
    expect(items[0]).toHaveTextContent("图 1");
    expect(items[0]).toHaveTextContent("酒馆");
    expect(items[1]).toHaveTextContent("图 2");
    expect(items[1]).toHaveTextContent("主角");
    expect(items[2]).toHaveTextContent("图 3");
    expect(items[2]).toHaveTextContent("缺资产图");
    expect(items[2]).toHaveTextContent("张三");
    expect(items[3]).toHaveTextContent("图 4");
    expect(items[3]).toHaveTextContent("未登记");
    expect(items[3]).toHaveTextContent("路人");

    expect(within(items[2]).queryByRole("button", { name: /查看.*大图/ })).not.toBeInTheDocument();
    expect(within(items[3]).queryByRole("button", { name: /查看.*大图/ })).not.toBeInTheDocument();

    await user.click(within(items[0]).getByRole("button", { name: "查看「图 1 · 酒馆」的大图" }));
    const viewer = await screen.findByRole("dialog", { name: "图 1 · 酒馆" });
    expect(within(viewer).getByRole("img", { name: "图 1 · 酒馆" })).toHaveAttribute(
      "src",
      "/api/v1/files/proj/scenes/%E9%85%92%E9%A6%86.png?v=34",
    );
  });
});



const CANDIDATES = {
  character: [
    { name: "主角", imagePath: null },
    { name: "张三", imagePath: "/files/characters/zs.png" },
  ],
  scene: [{ name: "酒馆", imagePath: null }],
  prop: [{ name: "长剑", imagePath: null }],
};

describe("MentionPicker", () => {

  const tree = {
    character: ["林微", "林微/雨衣"].map(name => ({ name, imagePath: null })),
    scene: ["客厅", "客厅/反打视角", "客厅/夜景", "客厅/窗边", "客厅/雨天", "厨房"].map(name => ({ name, imagePath: null })),
  };

  it("counts owners, folds long families and navigates only visible options", async () => {
    const onSelect = vi.fn();
    const onSelectSpeech = vi.fn();
    render(<MentionPicker open query="" candidates={tree} onSelect={onSelect} onSelectSpeech={onSelectSpeech} onClose={vi.fn()} />);
    expect(screen.getByRole("tab", { name: "全部 3" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /商品/ })).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "林微 1 个造型" })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("picker-say-林微"));
    await userEvent.click(screen.getByTestId("picker-say-林微/雨衣"));
    expect(onSelectSpeech.mock.calls).toEqual([["林微"], ["林微/雨衣"]]);
    expect(onSelect).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("tab", { name: "场景 2" }));
    expect(screen.getByRole("option", { name: "客厅 4 个变体" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "反打视角" })).toHaveTextContent(/^反打视角$/);
    expect(screen.queryByText("窗边")).not.toBeInTheDocument();
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(onSelect).toHaveBeenLastCalledWith({ type: "scene", name: "客厅/反打视角" });
    await userEvent.keyboard("{ArrowDown}{ArrowDown}{Tab}");
    expect(onSelect).toHaveBeenLastCalledWith({ type: "scene", name: "厨房" });
    await userEvent.click(screen.getByRole("button", { name: "展开其余 2 项" }));
    expect(screen.getByRole("option", { name: "窗边" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "收起" }));
    expect(screen.queryByText("窗边")).not.toBeInTheDocument();
  });

  it("automatically expands a matching owner and identifies child-only hits across tabs", async () => {
    const view = (query: string) => <MentionPicker open query={query} candidates={tree} onSelect={vi.fn()} onClose={vi.fn()} />;
    const { rerender } = render(view(""));
    await userEvent.click(screen.getByRole("tab", { name: "角色 1" }));
    rerender(view("客厅"));
    expect(screen.getByRole("tab", { name: "全部 1", selected: true })).toBeInTheDocument();
    expect(screen.getAllByRole("option")).toHaveLength(5);
    expect(screen.getByRole("option", { name: "雨天" })).toBeInTheDocument();
    rerender(view("雨"));
    expect(screen.getByRole("option", { name: "雨天 · 客厅" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "雨衣 · 林微" })).toBeInTheDocument();
    expect(screen.getAllByRole("option")).toHaveLength(2);
  });

  it("matches a candidate whose stored name and typed query differ in NFC/NFD form", () => {
    const nameNfd = "Hiếu".normalize("NFD");
    const queryNfc = "Hiếu".normalize("NFC");
    expect(nameNfd).not.toBe(queryNfc);
    const altCandidates = {
      character: [{ name: nameNfd, imagePath: null }],
      scene: [],
      prop: [],
    };
    render(
      <MentionPicker
        open
        query={queryNfc}
        candidates={altCandidates}
        onSelect={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText(nameNfd)).toBeInTheDocument();
  });

  it("supports ArrowDown/ArrowUp/Enter keyboard navigation", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(
      <MentionPicker
        open
        query=""
        candidates={CANDIDATES}
        onSelect={onSelect}
        onClose={vi.fn()}
      />,
    );
    await user.keyboard("{ArrowDown}{ArrowDown}");
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent("酒馆");
    await user.keyboard("{ArrowUp}{Enter}");
    expect(onSelect).toHaveBeenCalledWith({ type: "character", name: "张三" });
  });

  it("Shift+Tab does not trigger selection nor preventDefault (keeps a11y focus reversal)", () => {
    const onSelect = vi.fn();
    const onClose = vi.fn();
    render(
      <MentionPicker
        open
        query=""
        candidates={CANDIDATES}
        onSelect={onSelect}
        onClose={onClose}
      />,
    );
    const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey: true, cancelable: true });
    window.dispatchEvent(event);
    expect(onSelect).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(false);

    const tabEvent = new KeyboardEvent("keydown", { key: "Tab", cancelable: true });
    window.dispatchEvent(tabEvent);
    expect(onSelect).toHaveBeenCalled();
    expect(tabEvent.defaultPrevented).toBe(true);
  });

  it("intercepts Enter in capture phase before a focused editor handles it as a newline", () => {
    const onSelect = vi.fn();
    const editorKeyDown = vi.fn();
    render(
      <div>
        <div role="textbox" tabIndex={0} onKeyDown={editorKeyDown} />
        <MentionPicker open query="酒馆" candidates={CANDIDATES} onSelect={onSelect} onClose={vi.fn()} />
      </div>,
    );
    const editor = screen.getByRole("textbox");
    editor.focus();
    const enterEvent = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    editor.dispatchEvent(enterEvent);
    expect(onSelect).toHaveBeenCalledWith({ type: "scene", name: "酒馆" });
    expect(enterEvent.defaultPrevented).toBe(true);
    expect(editorKeyDown).not.toHaveBeenCalled();
  });
});

it("highlights speech, keeps the source read-only and closes suggestions with Escape", async () => {
  const user = userEvent.setup();
  render(<ControlledCard unit={mkUnit({ text: '<say who="主角">到家了</say>', source_text: "旧城的傍晚" })} />);
  expect(screen.getByTitle("主角")).toHaveTextContent("到家了");
  const source = screen.getByText("旧城的傍晚");
  expect(source.closest("details")).not.toHaveAttribute("open");
  expect(source.closest('input, textarea, [contenteditable]:not([contenteditable="false"])')).toBeNull();
  await user.type(screen.getByRole("combobox"), " @");
  await screen.findByRole("listbox");
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
});

it("exits active say mark with ArrowRight at the end of a paragraph", async () => {
  const user = userEvent.setup();
  let latest = "";
  render(
    <ControlledCard
      unit={mkUnit({ text: "" })}
      onChange={(next) => {
        latest = next;
      }}
    />,
  );
  const editor = screen.getByRole("combobox");
  await user.type(editor, "车窗内传来 @主");
  await user.click(await screen.findByTestId("picker-say-主角"));
  await user.keyboard("别等我了{ArrowRight}，汽笛长鸣。");
  expect(latest).toBe('车窗内传来 <say who="主角">别等我了</say>，汽笛长鸣。');
});

it("keeps inline action buttons reachable via keyboard Tab and hides them on outside blur", async () => {
  const user = userEvent.setup();
  render(
    <div>
      <RichPromptEditor
        variant="inline"
        value="镜头推进"
        onChange={vi.fn()}
        ariaLabel="镜头正文"
      />
      <button type="button">外部按钮</button>
    </div>,
  );
  expect(screen.queryByTestId("rich-prompt-insert-say")).not.toBeInTheDocument();
  await user.click(screen.getByRole("combobox", { name: "镜头正文" }));
  expect(screen.getByTestId("rich-prompt-insert-mention")).toBeInTheDocument();
  await user.tab();
  expect(screen.getByTestId("rich-prompt-insert-mention")).toHaveFocus();
  await user.tab();
  expect(screen.getByTestId("rich-prompt-insert-say")).toHaveFocus();
  await user.tab();
  expect(screen.getByRole("button", { name: "外部按钮" })).toHaveFocus();
  expect(screen.queryByTestId("rich-prompt-insert-say")).not.toBeInTheDocument();
});

it("degrades pasted say tags to plain text when enableSpeech is false", () => {
  const onChange = vi.fn();
  render(
    <RichPromptEditor
      value=""
      enableMentions={false}
      enableSpeech={false}
      onChange={onChange}
      ariaLabel="画面提示词"
    />,
  );
  const editor = screen.getByRole("textbox", { name: "画面提示词" });
  fireEvent.paste(editor, {
    clipboardData: {
      getData: (type: string) => (type === "text/plain" ? '镜头缓推 <say who="主角">你好</say>' : ""),
    },
  });
  expect(onChange).toHaveBeenLastCalledWith("镜头缓推 你好");
  expect(screen.queryByTestId("say-speaker-badge")).not.toBeInTheDocument();

  fireEvent.paste(editor, {
    clipboardData: {
      getData: (type: string) => {
        if (type === "text/plain") return "再见";
        if (type === "text/html") return '<span data-say-who="主角">再见</span>';
        return "";
      },
    },
  });
  expect(onChange).toHaveBeenLastCalledWith("镜头缓推 你好再见");
  expect(screen.queryByTestId("say-speaker-badge")).not.toBeInTheDocument();
});


it("refreshes the speaker warning when the first asset arrives or changes kind", () => {
  const props = { value: '<say who="主角">到家了</say>', onChange: vi.fn(), ariaLabel: "视频提示词" };
  const view = render(<RichPromptEditor {...props} />);
  const badge = () => screen.getByTestId("say-speaker-badge");
  expect(badge()).not.toHaveAttribute("data-invalid");
  view.rerender(<RichPromptEditor {...props} lookup={{ 酒馆: "scene" }} />);
  expect(badge()).toHaveAttribute("data-invalid", "true");
  view.rerender(<RichPromptEditor {...props} lookup={{ 主角: "prop" }} />);
  expect(badge()).toHaveAttribute("data-invalid", "true");
  view.rerender(<RichPromptEditor {...props} lookup={{ 主角: "character" }} />);
  expect(badge()).not.toHaveAttribute("data-invalid");
});

it("参考图按草稿角度展开并重新编号，预览收到未保存的选择", async () => {
  const { API } = await import("@/api");
  const preview = vi.spyOn(API, "previewReferenceUnitPrompt").mockResolvedValue({ text: "preview", references: [], warnings: [], unavailable: null });
  useProjectsStore.setState({ currentProjectData: { ...PROJECT,
    characters: { 主角: { description: "", character_sheet: "front.png", views: { back: "back.png" } } },
    props: { 长剑: { description: "", prop_sheet: "sword.png" } },
  } });
  const selection = { 主角: ["back", "front"] } satisfies NonNullable<ReferenceVideoUnit["reference_views"]>;
  render(<ShotReferencePromptEditor unit={mkUnit()} projectName="proj" episode={1}
    value="@[主角] 拿起 @[长剑]" onChange={vi.fn()} referenceViews={selection} />);
  const items = screen.getAllByRole("listitem");
  expect(items).toHaveLength(3);
  for (const [index, path] of ["back.png", "front.png", "sword.png"].entries()) {
    expect(items[index]).toHaveTextContent(`图 ${index + 1}`);
    expect(within(items[index]).getByRole("img")).toHaveAttribute("src", expect.stringContaining(path));
  }
  fireEvent.click(screen.getByTitle("参考生视频提示词"));
  await screen.findByText("preview");
  expect(preview).toHaveBeenCalledWith("proj", 1, "E1U1", "@[主角] 拿起 @[长剑]", expect.objectContaining({ reference_views: selection }));
  preview.mockRestore();
});

it("点击参考生视频参考图卡片移除按钮会同步清除正文对应提及", () => {
  const onChange = vi.fn();
  useProjectsStore.setState({ currentProjectData: { ...PROJECT,
    characters: { 主角: { description: "", character_sheet: "front.png" } },
    props: { 长剑: { description: "", prop_sheet: "sword.png" } },
  } });
  render(<ShotReferencePromptEditor unit={mkUnit()} projectName="proj" episode={1}
    value="近景，@[主角] 拿起 @[长剑]" onChange={onChange} />);
  fireEvent.click(screen.getByRole("button", { name: "移除参考图 · 主角" }));
  expect(onChange).toHaveBeenCalledWith("近景，拿起 @[长剑]");
});
