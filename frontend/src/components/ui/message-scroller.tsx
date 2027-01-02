import * as React from "react"
import { mergeProps } from "@base-ui/react/merge-props"
import { useRender } from "@base-ui/react/use-render"
import { cn } from "cn"
import { useTranslation } from "react-i18next"
import { ArrowDownIcon } from "lucide-react"

import { Button } from "@/components/ui/button"

const DEFAULT_EDGE_THRESHOLD = 8
const SCROLL_KEYS = new Set(["ArrowDown", "ArrowUp", "End", "Home", "PageDown", "PageUp", " "])

export type MessageScrollerDefaultScrollPosition = "start" | "end" | "last-anchor"
export type MessageScrollerButtonDirection = "start" | "end"
export type MessageScrollerScrollAlign = "start" | "center" | "end" | "nearest"

export interface MessageScrollerScrollOptions {
  align?: MessageScrollerScrollAlign
  behavior?: ScrollBehavior
  scrollMargin?: number
}

export interface MessageScrollerScrollable {
  start: boolean
  end: boolean
}

export interface MessageScrollerVisibilityState {
  currentAnchorId: string | null
  visibleMessageIds: string[]
}

const EMPTY_SCROLLABLE: MessageScrollerScrollable = { start: false, end: false }
const EMPTY_VISIBILITY: MessageScrollerVisibilityState = {
  currentAnchorId: null,
  visibleMessageIds: [],
}

interface SnapshotStore<T> {
  getSnapshot: () => T
  setSnapshot: (next: T) => void
  subscribe: (listener: () => void) => () => void
}

function createSnapshotStore<T>(
  initial: T,
  equals: (a: T, b: T) => boolean
): SnapshotStore<T> {
  let value = initial
  const listeners = new Set<() => void>()
  return {
    getSnapshot: () => value,
    setSnapshot: (next: T) => {
      if (equals(value, next)) return
      value = next
      listeners.forEach((listener) => listener())
    },
    subscribe: (listener: () => void) => {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
  }
}

interface MessageScrollerContextValue {
  scrollToEnd: (options?: MessageScrollerScrollOptions) => boolean
  scrollToStart: (options?: MessageScrollerScrollOptions) => boolean
  scrollToMessage: (messageId: string, options?: MessageScrollerScrollOptions) => boolean
  setRootElement: (node: HTMLDivElement | null) => void
  setViewportElement: (node: HTMLDivElement | null) => void
  setContentElement: (node: HTMLDivElement | null) => void
  syncAfterScroll: () => void
  handleContentResize: () => void
  userScrollIntent: (upward?: boolean) => void
  stateStore: SnapshotStore<MessageScrollerScrollable>
  pendingDefaultScrollStore: SnapshotStore<boolean>
  visibilityStore: SnapshotStore<MessageScrollerVisibilityState>
}

const MessageScrollerContext = React.createContext<MessageScrollerContextValue | null>(null)

function useMessageScrollerContext(): MessageScrollerContextValue {
  const ctx = React.useContext(MessageScrollerContext)
  if (!ctx) {
    throw new Error("useMessageScroller must be used within a MessageScroller.")
  }
  return ctx
}

function assignRef<T>(ref: React.Ref<T> | undefined, value: T | null): void {
  if (typeof ref === "function") {
    ref(value)
  } else if (ref && "current" in ref) {
    ;(ref as React.MutableRefObject<T | null>).current = value
  }
}

function scrollViewportTo(viewport: HTMLElement, top: number, behavior: ScrollBehavior): void {
  const clamped = Math.max(0, top)
  if (behavior === "smooth" && typeof viewport.scrollTo === "function") {
    viewport.scrollTo({ top: clamped, behavior })
    return
  }
  viewport.scrollTop = clamped
}

interface MessageScrollerProviderProps {
  children?: React.ReactNode
  autoScroll?: boolean
  defaultScrollPosition?: MessageScrollerDefaultScrollPosition
  scrollEdgeThreshold?: number
  scrollPreviousItemPeek?: number
  scrollMargin?: number
}

function MessageScrollerProvider({
  children,
  autoScroll = false,
  defaultScrollPosition = "end",
  scrollEdgeThreshold = DEFAULT_EDGE_THRESHOLD,
}: MessageScrollerProviderProps) {
  const [stores] = React.useState(() => ({
    stateStore: createSnapshotStore<MessageScrollerScrollable>(
      EMPTY_SCROLLABLE,
      (a, b) => a.start === b.start && a.end === b.end
    ),
    pendingDefaultScrollStore: createSnapshotStore<boolean>(
      defaultScrollPosition === "end" || defaultScrollPosition === "last-anchor",
      (a, b) => a === b
    ),
    visibilityStore: createSnapshotStore<MessageScrollerVisibilityState>(
      EMPTY_VISIBILITY,
      (a, b) => a === b
    ),
  }))

  const rootRef = React.useRef<HTMLDivElement | null>(null)
  const viewportRef = React.useRef<HTMLDivElement | null>(null)
  const contentRef = React.useRef<HTMLDivElement | null>(null)
  const autoScrollRef = React.useRef(autoScroll)
  const thresholdRef = React.useRef(scrollEdgeThreshold)
  const defaultPosRef = React.useRef(defaultScrollPosition)
  const defaultAppliedRef = React.useRef(false)
  const modeRef = React.useRef<"following-bottom" | "free-scrolling">(
    autoScroll ? "following-bottom" : "free-scrolling"
  )
  const lastScrollTopRef = React.useRef(0)
  const programmaticTargetRef = React.useRef<number | null>(null)
  const autoscrollingRef = React.useRef(false)
  const autoscrollTimerRef = React.useRef<number | null>(null)
  const stateFrameRef = React.useRef<number | null>(null)

  React.useLayoutEffect(() => {
    autoScrollRef.current = autoScroll
    thresholdRef.current = scrollEdgeThreshold
    if (defaultPosRef.current !== defaultScrollPosition) {
      defaultPosRef.current = defaultScrollPosition
      defaultAppliedRef.current = false
    }
  }, [autoScroll, scrollEdgeThreshold, defaultScrollPosition])

  const applyScrollableAttrs = React.useCallback((state: MessageScrollerScrollable) => {
    const label = [state.start && "start", state.end && "end"].filter(Boolean).join(" ")
    for (const node of [rootRef.current, viewportRef.current]) {
      if (!node) continue
      if (label) node.setAttribute("data-scrollable", label)
      else node.removeAttribute("data-scrollable")
    }
  }, [])

  // O(1) edge detection using viewport scroll geometry directly — no per-item getBoundingClientRect().
  const commitScrollState = React.useCallback(() => {
    const viewport = viewportRef.current
    if (!viewport) {
      applyScrollableAttrs(EMPTY_SCROLLABLE)
      stores.stateStore.setSnapshot(EMPTY_SCROLLABLE)
      return
    }
    const threshold = thresholdRef.current
    const scrollTop = viewport.scrollTop
    const distanceToBottom = viewport.scrollHeight - scrollTop - viewport.clientHeight
    const raw: MessageScrollerScrollable = {
      start: scrollTop > threshold,
      end: distanceToBottom > threshold,
    }
    const movedUp = scrollTop < lastScrollTopRef.current - 0.5
    lastScrollTopRef.current = scrollTop

    const matchesProgrammaticTarget =
      programmaticTargetRef.current !== null && Math.abs(scrollTop - programmaticTargetRef.current) <= 2
    if (matchesProgrammaticTarget) {
      programmaticTargetRef.current = null
    }

    if (autoScrollRef.current && !raw.end) {
      modeRef.current = "following-bottom"
    } else if (
      modeRef.current === "following-bottom" &&
      raw.end &&
      movedUp &&
      !matchesProgrammaticTarget &&
      !autoscrollingRef.current
    ) {
      modeRef.current = "free-scrolling"
    }

    const effective = modeRef.current === "following-bottom" ? { ...raw, end: false } : raw
    applyScrollableAttrs(effective)
    stores.stateStore.setSnapshot(effective)
  }, [applyScrollableAttrs, stores.stateStore])

  const scheduleStateCommit = React.useCallback(() => {
    if (stateFrameRef.current !== null) return
    stateFrameRef.current = window.requestAnimationFrame(() => {
      stateFrameRef.current = null
      commitScrollState()
    })
  }, [commitScrollState])

  const beginAutoscroll = React.useCallback(() => {
    autoscrollingRef.current = true
    if (autoscrollTimerRef.current !== null) window.clearTimeout(autoscrollTimerRef.current)
    autoscrollTimerRef.current = window.setTimeout(() => {
      autoscrollTimerRef.current = null
      autoscrollingRef.current = false
    }, 180)
  }, [])

  const scrollToEnd = React.useCallback(
    ({ behavior = "auto" }: MessageScrollerScrollOptions = {}) => {
      const viewport = viewportRef.current
      if (!viewport) return false
      modeRef.current = autoScrollRef.current ? "following-bottom" : "free-scrolling"
      const target = Math.max(0, viewport.scrollHeight - viewport.clientHeight)
      if (behavior === "smooth") {
        programmaticTargetRef.current = null
        beginAutoscroll()
      } else if (Math.abs(viewport.scrollTop - target) > 0.5) {
        programmaticTargetRef.current = target
      }
      scrollViewportTo(viewport, target, behavior)
      lastScrollTopRef.current = viewport.scrollTop
      commitScrollState()
      return true
    },
    [beginAutoscroll, commitScrollState]
  )

  const scrollToStart = React.useCallback(
    ({ behavior = "auto" }: MessageScrollerScrollOptions = {}) => {
      const viewport = viewportRef.current
      if (!viewport) return false
      modeRef.current = "free-scrolling"
      programmaticTargetRef.current = behavior === "smooth" ? null : 0
      scrollViewportTo(viewport, 0, behavior)
      lastScrollTopRef.current = viewport.scrollTop
      commitScrollState()
      return true
    },
    [commitScrollState]
  )

  const scrollToMessage = React.useCallback(
    (messageId: string, { align = "start", behavior = "auto" }: MessageScrollerScrollOptions = {}) => {
      const content = contentRef.current
      if (!content) return false
      const escaped = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(messageId) : messageId
      const target = content.querySelector<HTMLElement>(`[data-message-id="${escaped}"]`)
      if (!target) return false
      modeRef.current = "free-scrolling"
      programmaticTargetRef.current = null
      target.scrollIntoView?.({ block: align, behavior })
      scheduleStateCommit()
      return true
    },
    [scheduleStateCommit]
  )

  const applyDefaultScroll = React.useCallback(() => {
    const viewport = viewportRef.current
    if (!viewport) return
    if (!defaultAppliedRef.current) {
      defaultAppliedRef.current = true
      if (defaultPosRef.current === "end" || defaultPosRef.current === "last-anchor") {
        scrollToEnd({ behavior: "auto" })
      } else {
        scrollToStart({ behavior: "auto" })
      }
    }
    stores.pendingDefaultScrollStore.setSnapshot(false)
  }, [scrollToEnd, scrollToStart, stores.pendingDefaultScrollStore])

  const handleContentResize = React.useCallback(() => {
    const viewport = viewportRef.current
    if (!viewport) return
    if (!defaultAppliedRef.current) {
      applyDefaultScroll()
      return
    }
    if (modeRef.current === "following-bottom" && autoScrollRef.current) {
      const target = Math.max(0, viewport.scrollHeight - viewport.clientHeight)
      if (Math.abs(viewport.scrollTop - target) > 0.5) {
        programmaticTargetRef.current = target
        viewport.scrollTop = target
      }
      lastScrollTopRef.current = target
      const next: MessageScrollerScrollable = { start: target > thresholdRef.current, end: false }
      applyScrollableAttrs(next)
      stores.stateStore.setSnapshot(next)
      return
    }
    scheduleStateCommit()
  }, [applyDefaultScroll, applyScrollableAttrs, scheduleStateCommit, stores.stateStore])

  const userScrollIntent = React.useCallback((upward?: boolean) => {
    programmaticTargetRef.current = null
    autoscrollingRef.current = false
    if (autoscrollTimerRef.current !== null) {
      window.clearTimeout(autoscrollTimerRef.current)
      autoscrollTimerRef.current = null
    }
    if (upward && modeRef.current === "following-bottom") {
      modeRef.current = "free-scrolling"
    }
  }, [])

  const setRootElement = React.useCallback(
    (node: HTMLDivElement | null) => {
      rootRef.current = node
      if (node) applyScrollableAttrs(stores.stateStore.getSnapshot())
    },
    [applyScrollableAttrs, stores.stateStore]
  )

  const setViewportElement = React.useCallback(
    (node: HTMLDivElement | null) => {
      viewportRef.current = node
      if (node) {
        applyScrollableAttrs(stores.stateStore.getSnapshot())
        applyDefaultScroll()
      }
    },
    [applyDefaultScroll, applyScrollableAttrs, stores.stateStore]
  )

  const setContentElement = React.useCallback((node: HTMLDivElement | null) => {
    contentRef.current = node
  }, [])

  React.useLayoutEffect(() => {
    applyDefaultScroll()
  }, [applyDefaultScroll])

  React.useEffect(() => {
    return () => {
      if (stateFrameRef.current !== null) {
        window.cancelAnimationFrame(stateFrameRef.current)
        stateFrameRef.current = null
      }
      if (autoscrollTimerRef.current !== null) {
        window.clearTimeout(autoscrollTimerRef.current)
        autoscrollTimerRef.current = null
      }
    }
  }, [])

  const contextValue = React.useMemo<MessageScrollerContextValue>(
    () => ({
      scrollToEnd,
      scrollToStart,
      scrollToMessage,
      setRootElement,
      setViewportElement,
      setContentElement,
      syncAfterScroll: commitScrollState,
      handleContentResize,
      userScrollIntent,
      stateStore: stores.stateStore,
      pendingDefaultScrollStore: stores.pendingDefaultScrollStore,
      visibilityStore: stores.visibilityStore,
    }),
    [
      scrollToEnd,
      scrollToStart,
      scrollToMessage,
      setRootElement,
      setViewportElement,
      setContentElement,
      commitScrollState,
      handleContentResize,
      userScrollIntent,
      stores,
    ]
  )

  return (
    <MessageScrollerContext.Provider value={contextValue}>
      {children}
    </MessageScrollerContext.Provider>
  )
}

function usePendingDefaultScroll(): boolean {
  const { pendingDefaultScrollStore } = useMessageScrollerContext()
  return React.useSyncExternalStore(
    pendingDefaultScrollStore.subscribe,
    pendingDefaultScrollStore.getSnapshot,
    pendingDefaultScrollStore.getSnapshot
  )
}

function useMessageScroller() {
  const { scrollToEnd, scrollToMessage, scrollToStart } = useMessageScrollerContext()
  return React.useMemo(
    () => ({ scrollToEnd, scrollToMessage, scrollToStart }),
    [scrollToEnd, scrollToMessage, scrollToStart]
  )
}

function useMessageScrollerScrollable(): MessageScrollerScrollable {
  const { stateStore } = useMessageScrollerContext()
  return React.useSyncExternalStore(
    stateStore.subscribe,
    stateStore.getSnapshot,
    stateStore.getSnapshot
  )
}

function useMessageScrollerVisibility(): MessageScrollerVisibilityState {
  const { visibilityStore } = useMessageScrollerContext()
  return React.useSyncExternalStore(
    visibilityStore.subscribe,
    visibilityStore.getSnapshot,
    visibilityStore.getSnapshot
  )
}

function MessageScroller({
  className,
  ref,
  ...props
}: React.ComponentProps<"div">) {
  const { setRootElement } = useMessageScrollerContext()
  const pending = usePendingDefaultScroll()
  const mergedRef = React.useCallback(
    (node: HTMLDivElement | null) => {
      setRootElement(node)
      assignRef(ref, node)
    },
    [setRootElement, ref]
  )
  return (
    <div
      ref={mergedRef}
      data-slot="message-scroller"
      data-pending-scroll={pending ? "" : undefined}
      className={cn(
        "group/message-scroller relative flex size-full min-h-0 flex-col overflow-hidden",
        className
      )}
      {...props}
    />
  )
}

interface MessageScrollerViewportProps extends React.ComponentProps<"div"> {
  preserveScrollOnPrepend?: boolean
}

function MessageScrollerViewport({
  "aria-label": ariaLabel,
  className,
  onScroll,
  preserveScrollOnPrepend: _preserveScrollOnPrepend = true,
  ref,
  role,
  tabIndex,
  ...props
}: MessageScrollerViewportProps) {
  const { setViewportElement, syncAfterScroll, handleContentResize, userScrollIntent } =
    useMessageScrollerContext()
  const pending = usePendingDefaultScroll()
  const localRef = React.useRef<HTMLDivElement | null>(null)

  const mergedRef = React.useCallback(
    (node: HTMLDivElement | null) => {
      localRef.current = node
      setViewportElement(node)
      assignRef(ref, node)
    },
    [setViewportElement, ref]
  )

  React.useEffect(() => {
    const node = localRef.current
    if (!node || typeof ResizeObserver === "undefined") return
    let raf = 0
    const observer = new ResizeObserver(() => {
      window.cancelAnimationFrame(raf)
      raf = window.requestAnimationFrame(handleContentResize)
    })
    observer.observe(node)
    return () => {
      window.cancelAnimationFrame(raf)
      observer.disconnect()
    }
  }, [handleContentResize])

  React.useEffect(() => {
    const node = localRef.current
    if (!node) return
    const handleWheel = (event: WheelEvent) => userScrollIntent(event.deltaY < 0)
    const handleTouchMove = () => userScrollIntent()
    const handlePointerDown = () => userScrollIntent()
    const handleKeyDown = (event: KeyboardEvent) => {
      if (SCROLL_KEYS.has(event.key)) {
        userScrollIntent(event.key === "ArrowUp" || event.key === "PageUp" || event.key === "Home")
      }
    }
    node.addEventListener("wheel", handleWheel, { passive: true })
    node.addEventListener("touchmove", handleTouchMove, { passive: true })
    node.addEventListener("pointerdown", handlePointerDown, { passive: true })
    node.addEventListener("keydown", handleKeyDown)
    return () => {
      node.removeEventListener("wheel", handleWheel)
      node.removeEventListener("touchmove", handleTouchMove)
      node.removeEventListener("pointerdown", handlePointerDown)
      node.removeEventListener("keydown", handleKeyDown)
    }
  }, [userScrollIntent])

  return (
    <div
      ref={mergedRef}
      role={role ?? "region"}
      aria-label={ariaLabel ?? "Messages"}
      tabIndex={tabIndex ?? 0}
      data-slot="message-scroller-viewport"
      data-pending-scroll={pending ? "" : undefined}
      // 去掉上游的 scrollbar-thin 与自动滚动时隐藏滑块：元素一旦设置 scrollbar-width / scrollbar-color，
      // Chromium 就不再使用 index.css 里统一的滚动条样式。补 relative：滚动容器须是定位元素。
      // 滚动跟随由原语负责；禁用浏览器锚定，避免异步正文缩短时向上补偿被原语误判为用户上翻。
      className={cn(
        "relative size-full min-h-0 min-w-0 scroll-fade-b scrollbar-gutter-stable overflow-y-auto overscroll-contain [overflow-anchor:none] contain-content data-pending-scroll:invisible",
        className
      )}
      onScroll={(event) => {
        syncAfterScroll()
        onScroll?.(event)
      }}
      {...props}
    />
  )
}

interface MessageScrollerContentProps extends React.ComponentProps<"div"> {
  spacerClassName?: string
}

function MessageScrollerContent({
  "aria-relevant": ariaRelevant,
  className,
  ref,
  role,
  spacerClassName: _spacerClassName,
  ...props
}: MessageScrollerContentProps) {
  const { setContentElement, handleContentResize } = useMessageScrollerContext()
  const localRef = React.useRef<HTMLDivElement | null>(null)

  const mergedRef = React.useCallback(
    (node: HTMLDivElement | null) => {
      localRef.current = node
      setContentElement(node)
      assignRef(ref, node)
    },
    [setContentElement, ref]
  )

  React.useEffect(() => {
    const node = localRef.current
    if (!node || typeof ResizeObserver === "undefined") return
    let raf = 0
    const observer = new ResizeObserver(() => {
      window.cancelAnimationFrame(raf)
      raf = window.requestAnimationFrame(handleContentResize)
    })
    observer.observe(node)
    return () => {
      window.cancelAnimationFrame(raf)
      observer.disconnect()
    }
  }, [handleContentResize])

  return (
    <div
      ref={mergedRef}
      role={role ?? "log"}
      aria-relevant={ariaRelevant ?? "additions"}
      data-slot="message-scroller-content"
      className={cn("flex h-max min-h-full flex-col px-3 pt-4", className)}
      {...props}
    />
  )
}

interface MessageScrollerItemProps extends React.ComponentProps<"div"> {
  messageId?: string
  scrollAnchor?: boolean
}

function MessageScrollerItem({
  className,
  messageId,
  scrollAnchor = false,
  ...props
}: MessageScrollerItemProps) {
  return (
    <div
      data-slot="message-scroller-item"
      data-message-id={messageId}
      data-scroll-anchor={scrollAnchor ? "true" : "false"}
      className={cn("min-w-0 shrink-0", className)}
      {...props}
    />
  )
}

interface MessageScrollerButtonProps
  extends Omit<useRender.ComponentProps<"button">, "direction">,
    Pick<React.ComponentProps<typeof Button>, "variant" | "size"> {
  behavior?: ScrollBehavior
  direction?: MessageScrollerButtonDirection
}

function MessageScrollerButton({
  behavior = "smooth",
  direction = "end",
  className,
  children,
  onClick,
  render,
  tabIndex,
  type = "button",
  variant = "secondary",
  size = "icon-sm",
  ...props
}: MessageScrollerButtonProps) {
  const { t } = useTranslation("common")
  const { scrollToEnd, scrollToStart, stateStore } = useMessageScrollerContext()
  const active = React.useSyncExternalStore(
    stateStore.subscribe,
    () => (direction === "start" ? stateStore.getSnapshot().start : stateStore.getSnapshot().end),
    () => (direction === "start" ? stateStore.getSnapshot().start : stateStore.getSnapshot().end)
  )

  const handleClick = React.useCallback(
    (event: React.MouseEvent<HTMLButtonElement>) => {
      if (!active) return
      onClick?.(event)
      if (event.defaultPrevented) return
      event.currentTarget.blur()
      if (direction === "start") scrollToStart({ behavior })
      else scrollToEnd({ behavior })
    },
    [active, behavior, direction, onClick, scrollToEnd, scrollToStart]
  )

  return useRender({
    defaultTagName: "button",
    render: render ?? <Button variant={variant} size={size} />,
    props: mergeProps<"button">(
      {
        type,
        inert: !active,
        tabIndex: active ? tabIndex : -1,
        "data-slot": "message-scroller-button",
        "data-direction": direction,
        "data-active": active ? "true" : "false",
        "data-variant": variant,
        "data-size": size,
        onClick: handleClick,
        className: cn(
          "absolute inset-s-1/2 rounded-full -translate-x-1/2 border-border bg-background text-foreground transition-[translate,scale,opacity] duration-base ease-emphasized hover:bg-muted hover:text-foreground data-[active=false]:pointer-events-none data-[active=false]:scale-95 data-[active=false]:opacity-0 data-[active=true]:translate-y-0 data-[active=true]:scale-100 data-[active=true]:opacity-100 data-[direction=end]:bottom-4 data-[direction=end]:data-[active=false]:translate-y-2 data-[direction=start]:top-4 data-[direction=start]:data-[active=false]:-translate-y-2 rtl:translate-x-1/2 data-[direction=start]:[&_svg]:rotate-180",
          className
        ),
        children: children ?? (
          <>
            <ArrowDownIcon />
            <span className="sr-only">
              {direction === "end" ? t("jump_to_latest") : t("jump_to_start")}
            </span>
          </>
        ),
      } as React.ComponentProps<"button">,
      props
    ),
  })
}

export {
  MessageScrollerProvider,
  MessageScroller,
  MessageScrollerViewport,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerButton,
  useMessageScroller,
  useMessageScrollerScrollable,
  useMessageScrollerVisibility,
}
