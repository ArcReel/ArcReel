import type { CSSProperties } from "react"
import { useDesktopChromeTop } from "@/desktop/host"

export function useOverlayChrome() {
  const desktopTop = useDesktopChromeTop()
  return desktopTop > 0
    ? { "--desktop-chrome-top": `${desktopTop}px` } as CSSProperties
    : undefined
}
