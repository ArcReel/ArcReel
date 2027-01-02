import { createContext, memo, useContext, useEffect, useMemo, useState, type ComponentType, type MouseEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { parseAppLink } from "@/utils/app-link";
import { voidCall } from "@/utils/async";


interface LoadedStreamdown {
  Component: ComponentType<Record<string, unknown>>;
  remarkPlugins: unknown[];
  rehypePlugins: unknown[];
}

let cachedStreamdown: LoadedStreamdown | null = null;
let streamdownPromise: Promise<LoadedStreamdown | null> | null = null;

const CJK_ATTENTION_PUNCTUATION_CODES = Array.from(
  "「」『』（）【】《》“”‘’：，。、；！？—…·〔〕〈〉～«»",
).map((ch) => ch.charCodeAt(0));

function remarkCjkAttention(this: { data: () => Record<string, unknown> }) {
  const data = this.data();
  const extensions = (data.micromarkExtensions ??= []) as unknown[];
  extensions.push({ attentionMarkers: { null: CJK_ATTENTION_PUNCTUATION_CODES } });
}

export function preloadStreamMarkdown() {
  voidCall(loadStreamdownComponent());
}

async function loadStreamdownComponent(): Promise<LoadedStreamdown | null> {
  if (cachedStreamdown) return cachedStreamdown;
  if (streamdownPromise) return streamdownPromise;

  streamdownPromise = import("streamdown")
    .then((mod) => {
      const Comp = (mod as Record<string, unknown>).Streamdown ??
        (mod as Record<string, unknown>).default ??
        null;
      if (!Comp) {
        streamdownPromise = null;
        return null;
      }
      const loaded: LoadedStreamdown = {
        Component: Comp as ComponentType<Record<string, unknown>>,
        remarkPlugins: [...Object.values(mod.defaultRemarkPlugins), remarkCjkAttention, remarkAppLinks],
        rehypePlugins: buildRehypePlugins(mod.defaultRehypePlugins),
      };
      cachedStreamdown = loaded;
      return loaded;
    })
    .catch((error) => {
      console.warn("Failed to load Streamdown:", error);
      streamdownPromise = null;
      return null;
    });

  return streamdownPromise;
}

// 应用内链接：Streamdown 把所有链接渲染成「确认后新窗口打开」的按钮，站内链接要改成应用内跳转。
// 它没有导出默认的链接组件可供包装，所以由 remark 插件把站内链接节点换成自定义元素 `app-link`，
// 其余链接仍走 Streamdown 自己的渲染与外链确认。

const APP_LINK_TAG = "app-link";
const ALLOWED_TAGS = { [APP_LINK_TAG]: ["href"] };

interface MdastNode {
  type: string;
  url?: string;
  data?: Record<string, unknown>;
  children?: MdastNode[];
}

function markAppLinks(node: MdastNode): void {
  const link = node.type === "link" && node.url ? parseAppLink(node.url, window.location.origin) : null;
  if (link) {
    node.data = { ...node.data, hName: APP_LINK_TAG, hProperties: { href: link } };
  }
  node.children?.forEach(markAppLinks);
}

const remarkAppLinks = () => markAppLinks;

function AppLink({ href, children }: { href?: string; children?: ReactNode }) {
  const [, navigate] = useLocation();
  const link = href ? parseAppLink(href, window.location.origin) : null;
  if (!href || !link) return <span>{children}</span>;
  const handleClick = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    // 同一条审片链接可反复点击。标记跟随历史记录，复制地址时不携带。
    navigate(link, { state: { appLinkId: event.timeStamp } });
  };
  return (
    <a
      href={href}
      onClick={handleClick}
      data-streamdown="link"
      className="wrap-anywhere font-medium text-primary underline"
    >
      {children}
    </a>
  );
}

const COMPONENTS = { [APP_LINK_TAG]: AppLink };

// 键盘可达的横向滚动区：代码块与表格放不下时横向滚动，没有可聚焦的子元素，键盘用户要能
// 聚焦后用方向键滚动。Streamdown 把代码块 `code` 元素上的属性透传给外层的滚动容器，
// 标成可聚焦的区域；表格的滚动容器是它外层的包裹元素，属性只能落在表格上，因此只让
// 表格可聚焦（保留表格语义），聚焦后方向键滚动的是最近的滚动祖先。
// 排在默认插件之后，不会被清洗掉。区域名称作为插件参数随界面语言传入。

interface HastNode {
  type: string;
  tagName?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

interface ScrollRegionLabels {
  code: string;
  table: string;
}

function markScrollRegions(node: HastNode, labels: ScrollRegionLabels, parent?: HastNode): void {
  if (node.type === "element" && node.tagName === "code" && parent?.tagName === "pre") {
    node.properties = { ...node.properties, tabIndex: 0, role: "region", ariaLabel: labels.code };
  } else if (node.type === "element" && node.tagName === "table") {
    node.properties = { ...node.properties, tabIndex: 0, ariaLabel: labels.table };
  }
  node.children?.forEach((child) => markScrollRegions(child, labels, node));
}

const rehypeScrollRegions = (labels: ScrollRegionLabels) => (tree: HastNode) => markScrollRegions(tree, labels);

interface SanitizeSchema {
  tagNames?: string[];
  attributes?: Record<string, unknown>;
}

// 传入自定义 rehypePlugins 后，Streamdown 不再把 allowedTags 合进清洗白名单（只在默认插件时合并），
// 且向 Streamdown 传入非空 allowedTags 会关闭增量补全缓存并在每次增量上全量扫描 HTML 标签。
// 这里直接把 app-link 合进 rehypeSanitize 白名单（raw → sanitize → harden），不再向组件透传 allowedTags；
// 滚动区标记随语言在渲染时接上。
function buildRehypePlugins(defaults: Record<string, unknown>): unknown[] {
  const { raw, sanitize, harden } = defaults;
  const [rehypeSanitize, schema] = sanitize as [unknown, SanitizeSchema];
  const appLinkSchema: SanitizeSchema = {
    ...schema,
    tagNames: [...(schema.tagNames ?? []), ...Object.keys(ALLOWED_TAGS)],
    attributes: { ...schema.attributes, ...ALLOWED_TAGS },
  };
  return [raw, [rehypeSanitize, appLinkSchema], harden];
}

// 代码块的焦点：Streamdown 的代码块主体按需加载，分块到达时整块替换先渲染的占位节点，
// 此前聚焦在代码块上的焦点会落回 body。记下聚焦的是第几个代码块，节点被替换后把焦点
// 交给同一位置的新节点；焦点已经移到别处时不抢回。
// 在消息列表容器上统一委托单个监听，避免每条消息各挂一个 MutationObserver。

const CODE_BLOCK_BODY = '[data-streamdown="code-block-body"]';

export const CodeBlockFocusDelegatedContext = createContext(false);

export function useKeepCodeBlockFocus(root: HTMLElement | null): void {
  useEffect(() => {
    if (!root) return;
    let focused: { node: HTMLElement; index: number } | null = null;
    let observing = false;
    const codeBlocks = () => Array.from(root.querySelectorAll<HTMLElement>(CODE_BLOCK_BODY));

    const stopObserving = () => {
      if (observing) {
        observer.disconnect();
        observing = false;
      }
    };

    const observer = new MutationObserver(() => {
      if (!focused || focused.node.isConnected) return;
      const { index } = focused;
      focused = null;
      stopObserving();
      if (document.activeElement && document.activeElement !== document.body) return;
      codeBlocks()[index]?.focus({ preventScroll: true });
    });

    const onFocusIn = (event: FocusEvent) => {
      const target = event.target;
      if (target instanceof HTMLElement && target.matches(CODE_BLOCK_BODY)) {
        focused = { node: target, index: codeBlocks().indexOf(target) };
        if (!observing) {
          observer.observe(root, { childList: true, subtree: true });
          observing = true;
        }
      } else {
        focused = null;
        stopObserving();
      }
    };
    const onFocusOut = () => {
      const previous = focused;
      if (!previous) return;
      queueMicrotask(() => {
        if (focused === previous && previous.node.isConnected) {
          focused = null;
          stopObserving();
        }
      });
    };

    root.addEventListener("focusin", onFocusIn);
    root.addEventListener("focusout", onFocusOut);
    return () => {
      root.removeEventListener("focusin", onFocusIn);
      root.removeEventListener("focusout", onFocusOut);
      stopObserving();
    };
  }, [root]);
}

interface StreamMarkdownProps {
  content: string;
  size?: "default" | "compact";
  streaming?: boolean;
}

export const StreamMarkdown = memo(function StreamMarkdown({
  content,
  size = "default",
  streaming = false,
}: StreamMarkdownProps) {
  const { t } = useTranslation("dashboard");
  const delegated = useContext(CodeBlockFocusDelegatedContext);
  const [streamdown, setStreamdown] = useState<LoadedStreamdown | null>(() => cachedStreamdown);
  const [root, setRoot] = useState<HTMLDivElement | null>(null);
  // 历史消息首次以非流式挂载时使用 static 模式跳过分块开销；曾流式渲染过的消息保持 streaming 模式，
  // 避免流式结束切回 static 时整篇卸载并同步全量重解析造成长任务毛刺。
  const [everStreamed, setEverStreamed] = useState(streaming);
  if (streaming && !everStreamed) {
    setEverStreamed(true);
  }
  useKeepCodeBlockFocus(delegated ? null : root);
  const codeLabel = t("chat_code_block_label");
  const tableLabel = t("chat_table_label");
  const rehypePlugins = useMemo(
    () => streamdown && [...streamdown.rehypePlugins, [rehypeScrollRegions, { code: codeLabel, table: tableLabel }]],
    [streamdown, codeLabel, tableLabel],
  );

  const translations = useMemo(
    () => ({
      close: t("chat_md_close"),
      copied: t("chat_md_copied"),
      copyCode: t("chat_md_copy_code"),
      copyLink: t("chat_md_copy_link"),
      copyTable: t("chat_md_copy_table"),
      copyTableAsCsv: t("chat_md_copy_table_as", { format: "CSV" }),
      copyTableAsMarkdown: t("chat_md_copy_table_as", { format: "Markdown" }),
      copyTableAsTsv: t("chat_md_copy_table_as", { format: "TSV" }),
      downloadDiagram: t("chat_md_download_diagram"),
      downloadDiagramAsMmd: t("chat_md_download_diagram_as", { format: "MMD" }),
      downloadDiagramAsPng: t("chat_md_download_diagram_as", { format: "PNG" }),
      downloadDiagramAsSvg: t("chat_md_download_diagram_as", { format: "SVG" }),
      downloadFile: t("chat_md_download_file"),
      downloadImage: t("chat_md_download_image"),
      downloadTable: t("chat_md_download_table"),
      downloadTableAsCsv: t("chat_md_download_table_as", { format: "CSV" }),
      downloadTableAsMarkdown: t("chat_md_download_table_as", { format: "Markdown" }),
      exitFullscreen: t("chat_md_exit_fullscreen"),
      viewFullscreen: t("chat_md_view_fullscreen"),
      externalLinkWarning: t("chat_md_external_link_warning"),
      openExternalLink: t("chat_md_open_external_link"),
      openLink: t("chat_md_open_link"),
      imageNotAvailable: t("chat_md_image_not_available"),
      resetView: t("chat_md_reset_view"),
      zoomIn: t("chat_md_zoom_in"),
      zoomOut: t("chat_md_zoom_out"),
    }),
    [t],
  );

  useEffect(() => {
    if (streamdown) return;
    let mounted = true;

    voidCall(loadStreamdownComponent().then((component) => {
      if (!mounted || !component) return;
      setStreamdown(component);
    }));

    return () => {
      mounted = false;
    };
  }, [streamdown]);

  if (!streamdown) {
    return <div className="whitespace-pre-wrap wrap-break-word">{content || ""}</div>;
  }

  return (
    <div ref={delegated ? undefined : setRoot} className="contents">
      <streamdown.Component
        className={size === "compact" ? "markdown-body text-xs leading-5" : "markdown-body text-sm leading-6"}
        mode={everStreamed ? "streaming" : "static"}
        parseIncompleteMarkdown={streaming}
        remarkPlugins={streamdown.remarkPlugins}
        rehypePlugins={rehypePlugins}
        components={COMPONENTS}
        translations={translations}
      >
        {String(content || "")}
      </streamdown.Component>
    </div>
  );
});
