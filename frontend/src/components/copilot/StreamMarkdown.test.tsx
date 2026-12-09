import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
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

async function renderLoaded(content: string) {
  const view = render(<StreamMarkdown content={content} />);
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
    useAppStore.setState({ scrollTarget: null, playbackStart: null });
    useProjectsStore.setState({ currentProjectName: null, currentProjectData: null, projectDetailLoading: false });
    vi.restoreAllMocks();
  });

  it("单元链接跳到该集、选中单元并请求从起始时间播放，一次性参数不留在地址栏", async () => {
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: { generation_mode: "reference_video" } as never });
    const { container } = await renderLoaded("[E1U3 的问题](/app/projects/demo/episodes/2?unit=E1U3&t=4.5)");
    const onPlaybackStart = vi.fn();
    const unsubscribe = useAppStore.subscribe((state, previous) => {
      if (state.playbackStart && state.playbackStart !== previous.playbackStart) onPlaybackStart(state.playbackStart);
    });
    fireEvent.click(container.querySelector("a")!);
    unsubscribe();
    expect(window.location.pathname + window.location.search).toBe("/app/projects/demo/episodes/2");
    expect(useAppStore.getState().scrollTarget).toMatchObject({ type: "reference_unit", id: "E1U3" });
    expect(onPlaybackStart).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      resource_type: "reference_videos",
      resource_id: "E1U3",
      seconds: 4.5,
    }));
  });

  it("链接指向其他项目时保留定位参数，等待目标项目消费", async () => {
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: { generation_mode: "storyboard" } as never });
    const { container } = await renderLoaded("[问题](/app/projects/other/episodes/2?unit=E1U3&t=4.5)");
    fireEvent.click(container.querySelector("a")!);
    expect(window.location.pathname + window.location.search).toBe("/app/projects/other/episodes/2?unit=E1U3&t=4.5");
    expect(useAppStore.getState().scrollTarget).toBeNull();
    expect(useAppStore.getState().playbackStart).toBeNull();
  });

  it("当前项目的数据尚在加载时保留定位参数", async () => {
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: null, projectDetailLoading: true });
    const { container } = await renderLoaded("[问题](/app/projects/demo/episodes/1?unit=E1S02)");
    fireEvent.click(container.querySelector("a")!);
    expect(window.location.pathname + window.location.search).toBe("/app/projects/demo/episodes/1?unit=E1S02");
    expect(useAppStore.getState().scrollTarget).toBeNull();
    expect(useAppStore.getState().playbackStart).toBeNull();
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
