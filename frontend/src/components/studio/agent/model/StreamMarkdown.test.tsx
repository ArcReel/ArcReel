import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import i18n from "@/i18n";
import { StreamMarkdown } from "./StreamMarkdown";

async function renderLoaded(content: string, streaming = false) {
  const view = render(<StreamMarkdown content={content} streaming={streaming} />);
  // 等实际按需模块加载完成，再断言 Markdown 结构，不把加载耗时计入查询超时。
  await act(async () => { await import("streamdown"); });
  await waitFor(() => {
    expect(view.container.querySelector(".markdown-body")).not.toBeNull();
  });
  return view;
}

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

it("StreamMarkdown 放行 app-link 时仍会过滤脚本、iframe、事件属性和危险链接", async () => {
  const { container } = await renderLoaded(
    '<script>alert(1)</script>\n\n' +
      '<iframe src="https://evil.example/embed"></iframe>\n\n' +
      '<img src="https://example.com/a.png" onerror="alert(1)" alt="pic" />\n\n' +
      '<b onclick="alert(1)">正文</b> ' +
      '<app-link href="javascript:alert(1)" onclick="alert(1)">链接</app-link>',
  );
  expect(container).toHaveTextContent("正文 链接");
  expect(container.querySelector("script, iframe, [onclick], [onerror], [href], a, button")).toBeNull();
});

describe("StreamMarkdown 应用内链接与流式切换", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it.each([false, true])("历史与流式消息中的镜头链接均可跳转 (streaming=%s)", async (streaming) => {
    const { container } = await renderLoaded(
      "[E2U3](/app/projects/demo/episodes/2?unit=E2U3&t=4.5)",
      streaming,
    );
    const link = container.querySelector("a")!;
    expect(link).toHaveAttribute("href", "/app/studio/demo/episodes/2/shots?t=4.5&shot=E2U3&preview=video");
    fireEvent.click(link);
    expect(window.location.href).toBe(link.href);
  });

  it("流式结束后关闭不完整补全并原地保留链接、表格与代码区域", async () => {
    const md =
      "见 [E2U3](/app/projects/demo/episodes/2?unit=E2U3&t=4.5)\n\n" +
      "```ts\nconst ok = true;\n```\n\n| A |\n| --- |\n| B |";
    const view = await renderLoaded(md, true);
    const code = screen.getByRole("region", { name: "代码块" });
    const table = screen.getByRole("table", { name: "表格" });
    expect(view.container.querySelector("a")).toHaveAttribute(
      "href",
      "/app/studio/demo/episodes/2/shots?t=4.5&shot=E2U3&preview=video",
    );

    view.rerender(<StreamMarkdown content={md} streaming={false} />);
    await waitFor(() => {
      expect(view.container.querySelector("a")).toHaveAttribute(
        "href",
        "/app/studio/demo/episodes/2/shots?t=4.5&shot=E2U3&preview=video",
      );
    });
    expect(screen.getByRole("region", { name: "代码块" })).toBe(code);
    expect(screen.getByRole("table", { name: "表格" })).toBe(table);
  });

  it.each(["//example.com/app/projects/x", "/api/v1/projects/x/export"])(
    "不把 %s 改写为应用内链接",
    async (href) => {
      const { container } = await renderLoaded(`[站点](${href})`);
      expect(container).toHaveTextContent("站点");
      expect(container.querySelector("a[href]")).toBeNull();
    },
  );

  it("点击 HTTPS 外链时仍需确认", async () => {
    const { container } = await renderLoaded("[站点](https://example.com/app/projects/x)");
    expect(container.querySelector("a[href]")).toBeNull();
    fireEvent.click(screen.getByText("站点"));
    expect(screen.getByRole("button", { name: "打开链接" })).toBeInTheDocument();
  });
});
