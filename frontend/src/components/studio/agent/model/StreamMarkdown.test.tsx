import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { StreamMarkdown } from "./StreamMarkdown";

const URL_ATTRS = ["href", "src", "xlink:href", "action", "formaction", "srcdoc", "data"];
const ACTIVE_TAGS = ["script", "iframe", "object", "embed", "form", "svg", "math", "style", "base", "meta", "link"];

function urlScheme(value: string): string {
  let start = 0;
  let end = value.length;
  while (start < end && value.charCodeAt(start) <= 0x20) start += 1;
  while (end > start && value.charCodeAt(end - 1) <= 0x20) end -= 1;
  const normalized = value.slice(start, end).replace(/[\t\n\r]/g, "");
  const match = /^([a-z][a-z0-9+.-]*):/i.exec(normalized);
  return match ? match[1].toLowerCase() : "";
}

function collectActiveContent(root: HTMLElement): string[] {
  const findings: string[] = [];
  for (const el of root.querySelectorAll("*")) {
    const tag = el.tagName.toLowerCase();
    if (ACTIVE_TAGS.includes(tag)) findings.push(`<${tag}>`);
    for (const attr of el.attributes) {
      const name = attr.name.toLowerCase();
      if (name.startsWith("on")) findings.push(`${tag}[${name}]`);
      if (name === "style" && /expression\(|url\(/i.test(attr.value)) {
        findings.push(`${tag}[style=${attr.value}]`);
      }
      if (URL_ATTRS.includes(name)) {
        const scheme = urlScheme(attr.value);
        const activeData = scheme === "data" && !/^\s*data:image\/(png|jpe?g|gif|webp);/i.test(attr.value);
        if (scheme === "javascript" || scheme === "vbscript" || activeData) {
          findings.push(`${tag}[${name}=${attr.value}]`);
        }
      }
    }
  }
  return findings;
}

function clickableElements(root: HTMLElement): string[] {
  return Array.from(
    root.querySelectorAll('a, button, [data-streamdown="link"]'),
    (el) => `<${el.tagName.toLowerCase()}>${el.textContent ?? ""}`,
  );
}

async function renderLoaded(content: string, streaming = false) {
  const view = render(<StreamMarkdown content={content} streaming={streaming} />);
  // 等实际按需模块加载完成，再断言 Markdown 结构，不把加载耗时计入查询超时。
  await act(async () => { await import("streamdown"); });
  await waitFor(() => {
    expect(view.container.querySelector(".markdown-body")).not.toBeNull();
  });
  return view;
}

const PAYLOADS: Record<string, string> = {
  "script 块": "<script>window.__marker = 1</script>",
  "img 事件属性": '<img src=x onerror="window.__marker = 1">',
  "svg 事件属性": '<svg onload="window.__marker = 1"><circle r="1"/></svg>',
  "math 内嵌 img": '<math><mtext><img src=x onerror="window.__marker = 1"></mtext></math>',
  "iframe srcdoc": '<iframe srcdoc="<script>window.__marker = 1</script>"></iframe>',
  "链接 javascript 协议": "[x](javascript:window.__marker=1)",
  "链接 data html": "[x](data:text/html,<script>window.__marker=1</script>)",
  "图片 javascript 协议": "![x](javascript:window.__marker=1)",
  "图片 data html": "![x](data:text/html,<script>window.__marker=1</script>)",
  "图片 data svg": "![x](data:image/svg+xml,%3Csvg%20onload%3D%22window.__marker%3D1%22%2F%3E)",
  "图片协议大小写混合": "![x](JaVaScRiPt:window.__marker=1)",
  "图片协议含制表符": "![x](java\tscript:window.__marker=1)",
  "图片协议实体编码": "![x](&#106;avascript:window.__marker=1)",
  "图片协议实体编码制表符": "![x](java&#9;script:window.__marker=1)",
  "图片 data 大小写混合": "![x](DaTa:text/html,window.__marker=1)",
  "图片 data 实体编码": "![x](&#100;ata:text/html,window.__marker=1)",
  "图片 data 十六进制实体": "![x](&#x64;ata:text/html,window.__marker=1)",
  "图片 data 实体编码换行": "![x](da&#10;ta:text/html,window.__marker=1)",
  "链接协议大小写混合": "[x](JaVaScRiPt:window.__marker=1)",
  "链接协议含制表符": "[x](java\tscript:window.__marker=1)",
  "链接协议含换行": "[x](<java\nscript:window.__marker=1>)",
  "链接协议含回车": "[x](<java\rscript:window.__marker=1>)",
  "链接协议前导空格": "[x]( javascript:window.__marker=1)",
  "链接协议前导控制字符": "[x](\u0001javascript:window.__marker=1)",
  "链接协议实体编码": "[x](&#106;avascript:window.__marker=1)",
  "链接协议冒号实体编码": "[x](javascript&colon;window.__marker=1)",
  "链接协议十六进制实体": "[x](&#x6A;&#x61;vascript:window.__marker=1)",
  "链接协议实体编码制表符": "[x](java&#9;script:window.__marker=1)",
  "链接协议实体编码换行": "[x](java&#10;script:window.__marker=1)",
  "链接协议实体编码前导控制字符": "[x](&#1;javascript:window.__marker=1)",
  "链接 data 大小写混合": "[x](DaTa:text/html,window.__marker=1)",
  "链接 data 实体编码": "[x](&#100;ata:text/html,window.__marker=1)",
  "链接 data 十六进制实体": "[x](&#x64;ata:text/html,window.__marker=1)",
  "链接 data 实体编码换行": "[x](da&#10;ta:text/html,window.__marker=1)",
  "引用式链接": "[x][r]\n\n[r]: javascript:window.__marker=1",
  "raw HTML 块链接": '<div>\n<a href="javascript:window.__marker=1">x</a>\n</div>',
  "行内 HTML 链接": 'text <a href="javascript:window.__marker=1">x</a> text',
  "行内 HTML 事件属性": 'text <b onclick="window.__marker=1">x</b> text',
  "行内 HTML 实体编码协议": 'text <a href="&#106;avascript:window.__marker=1">x</a>',
  "应用链接 javascript 协议": '<app-link href="javascript:window.__marker=1" onclick="window.__marker=1">x</app-link>',
  "应用链接实体编码协议": '<app-link href="&#106;avascript:window.__marker=1">x</app-link>',
  "autolink javascript": "<javascript:window.__marker=1>",
  "裸 URL autolink": "见 javascript:window.__marker=1 与后文",
  "autolink data": "<data:text/html,window.__marker=1>",
  "form formaction": '<form><button formaction="javascript:window.__marker=1">x</button></form>',
  "style 标签": "<style>body{background:url(javascript:window.__marker=1)}</style>",
};

describe("StreamMarkdown 切换语言", () => {
  afterEach(async () => {
    await act(async () => { await i18n.changeLanguage("zh"); });
  });

  it.each([false, true])("原地更新区域和复制按钮名称并保留滚动位置 (streaming=%s)", async (streaming) => {
    await renderLoaded("```js\nconst x = 1;\n```\n\n| A |\n| --- |\n| B |", streaming);
    const code = screen.getByRole("region", { name: "代码块" });
    const table = screen.getByRole("table", { name: "表格" });
    const tableScroller = table.parentElement!;
    const copyCode = screen.getByRole("button", { name: "复制代码" });
    const copyTable = screen.getByTitle("复制表格");
    code.scrollTop = 40;
    code.scrollLeft = 20;
    tableScroller.scrollTop = 30;
    tableScroller.scrollLeft = 10;

    for (const labels of [
      { language: "en", code: "Code block", table: "Table", copyCode: "Copy code", copyTable: "Copy table" },
      { language: "zh", code: "代码块", table: "表格", copyCode: "复制代码", copyTable: "复制表格" },
    ]) {
      await act(async () => { await i18n.changeLanguage(labels.language); });

      expect(screen.getByRole("region", { name: labels.code })).toBe(code);
      expect(screen.getByRole("table", { name: labels.table })).toBe(table);
      expect(screen.getByRole("button", { name: labels.copyCode })).toBe(copyCode);
      expect(screen.getByTitle(labels.copyTable)).toBe(copyTable);
      expect(table.parentElement).toBe(tableScroller);
      expect(code.scrollTop).toBe(40);
      expect(code.scrollLeft).toBe(20);
      expect(tableScroller.scrollTop).toBe(30);
      expect(tableScroller.scrollLeft).toBe(10);
    }
  });
});

describe("StreamMarkdown 混合 HTML 和 Markdown", () => {
  it("保留未闭合标签中的文本和后续加粗段落", async () => {
    const { container } = await renderLoaded("<div>abc\n\n**bold**");
    expect(container).toHaveTextContent("abc bold");
    expect(container.querySelector('[data-streamdown="strong"]')).toHaveTextContent("bold");
  });

  it("跨段落闭合标签时保留 emoji 和段落文本", async () => {
    const { container } = await renderLoaded("<div>😀\n\nend\n</div>");
    expect(container).toHaveTextContent("😀 end");
    expect(container.querySelector("p")).toHaveTextContent("end");
  });
});

describe("StreamMarkdown 渲染惰性", () => {
  it.each(Object.entries(PAYLOADS))("%s 渲染为惰性内容", async (_name, payload) => {
    await renderLoaded(`前文\n\n${payload}\n\n后文`);
    expect(collectActiveContent(document.body)).toEqual([]);
    expect(clickableElements(document.body)).toEqual([]);
  });

  it.each(Object.entries(PAYLOADS))("%s 在任意位置分两段增量渲染时每一步都是惰性内容", async (_name, payload) => {
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    const { rerender } = await renderLoaded("");
    const container = document.body;
    for (let cut = 1; cut < payload.length; cut += 1) {
      rerender(<StreamMarkdown content={payload.slice(0, cut)} />);
      expect(collectActiveContent(container), `cut=${cut} 前段`).toEqual([]);
      for (const el of container.querySelectorAll('a, button, [data-streamdown="link"]')) fireEvent.click(el);
      expect(screen.queryByRole("button", { name: "打开链接" }), `cut=${cut} 前段确认框`).not.toBeInTheDocument();
      expect(open, `cut=${cut} 前段打开窗口`).not.toHaveBeenCalled();
      rerender(<StreamMarkdown content={payload} />);
      expect(collectActiveContent(container), `cut=${cut} 全文`).toEqual([]);
      expect(clickableElements(container), `cut=${cut} 全文可点击元素`).toEqual([]);
    }
  });
});

describe("StreamMarkdown 应用内链接", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
    vi.restoreAllMocks();
  });

  it("历史消息中的镜头链接可复制，也可在工作台内定位到视频时间点", async () => {
    const { container } = await renderLoaded("[E2U3](/app/projects/demo/episodes/2?unit=E2U3&t=4.5)");
    const link = container.querySelector("a")!;
    expect(link).toHaveAttribute("href", "/app/studio/demo/episodes/2/shots?t=4.5&shot=E2U3&preview=video");
    fireEvent.click(link);
    expect(window.location.href).toBe(link.href);
  });

  it.each(["//example.com/app/projects/x", "https://example.com/app/projects/x", "/api/v1/projects/x/export"])(
    "非应用内链接 %s 仍走外链确认",
    async (href) => {
      const { container } = await renderLoaded(`[站点](${href})`);
      expect(container.querySelector("a")).toBeNull();
      expect(container.querySelector('[data-streamdown="link"]')?.tagName).toBe("BUTTON");
    },
  );
});
