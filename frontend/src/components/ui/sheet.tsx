import * as React from "react"
import { Dialog as SheetPrimitive } from "@base-ui/react/dialog"
import { cn } from "cn"

import { Button } from "@/components/ui/button"
import { useOverlayChrome } from "./use-overlay-chrome"
import { XIcon } from "lucide-react"
import { useTranslation } from "react-i18next"

function Sheet({ ...props }: SheetPrimitive.Root.Props) {
  return <SheetPrimitive.Root data-slot="sheet" {...props} />
}

function SheetTrigger({ ...props }: SheetPrimitive.Trigger.Props) {
  return <SheetPrimitive.Trigger data-slot="sheet-trigger" {...props} />
}

function SheetClose({ ...props }: SheetPrimitive.Close.Props) {
  return <SheetPrimitive.Close data-slot="sheet-close" {...props} />
}

function SheetPortal({ ...props }: SheetPrimitive.Portal.Props) {
  return <SheetPrimitive.Portal data-slot="sheet-portal" {...props} />
}

function SheetOverlay({ className, ...props }: SheetPrimitive.Backdrop.Props) {
  return (
    <SheetPrimitive.Backdrop
      data-slot="sheet-overlay"
      className={cn(
        "fixed inset-0 z-overlay bg-scrim transition-opacity duration-180 data-closed:opacity-0 data-ending-style:opacity-0 data-starting-style:opacity-0",
        className
      )}
      {...props}
    />
  )
}

function SheetContent({
  className,
  style,
  children,
  side = "right",
  showCloseButton = true,
  ...props
}: SheetPrimitive.Popup.Props & {
  side?: "top" | "right" | "bottom" | "left"
  showCloseButton?: boolean
}) {
  const { t } = useTranslation("common")
  const chromeStyle = useOverlayChrome()
  return (
    <SheetPortal>
      <SheetOverlay />
      <SheetPrimitive.Popup
        data-slot="sheet-content"
        style={
          chromeStyle
            ? typeof style === "function"
              ? (state) => ({ ...chromeStyle, ...style(state) })
              : { ...chromeStyle, ...style }
            : style
        }
        data-side={side}
        data-desktop-inset={chromeStyle ? "true" : undefined}
        className={cn(
          "fixed z-overlay flex max-w-[calc(100%-3rem)] flex-col bg-popover bg-clip-padding text-sm text-popover-foreground shadow-overlay",
          chromeStyle
            ? [
                "overflow-hidden",
                "data-[side=bottom]:inset-x-0 data-[side=bottom]:bottom-0 data-[side=bottom]:h-auto data-[side=bottom]:max-h-[calc(100dvh-var(--desktop-chrome-top)-1rem)] data-[side=bottom]:border-t",
                "data-[side=left]:top-(--desktop-chrome-top) data-[side=left]:bottom-[8px] data-[side=left]:left-[8px] data-[side=left]:h-auto data-[side=left]:w-md data-[side=left]:rounded-2xl data-[side=left]:border",
                "data-[side=right]:top-(--desktop-chrome-top) data-[side=right]:right-[8px] data-[side=right]:bottom-[8px] data-[side=right]:h-auto data-[side=right]:w-md data-[side=right]:rounded-2xl data-[side=right]:border",
                "data-[side=top]:inset-x-[8px] data-[side=top]:top-(--desktop-chrome-top) data-[side=top]:h-auto data-[side=top]:rounded-2xl data-[side=top]:border",
              ]
            : [
                "data-[side=bottom]:inset-x-0 data-[side=bottom]:bottom-0 data-[side=bottom]:h-auto data-[side=bottom]:border-t",
                "data-[side=left]:inset-y-0 data-[side=left]:left-0 data-[side=left]:h-full data-[side=left]:w-md data-[side=left]:border-r",
                "data-[side=right]:inset-y-0 data-[side=right]:right-0 data-[side=right]:h-full data-[side=right]:w-md data-[side=right]:border-l",
                "data-[side=top]:inset-x-0 data-[side=top]:top-0 data-[side=top]:h-auto data-[side=top]:border-b",
              ],
          "max-md:data-[side=bottom]:max-w-none max-md:data-[side=bottom]:w-full max-md:data-[side=bottom]:rounded-t-2xl max-md:data-[side=bottom]:max-h-[90dvh] max-md:data-[side=bottom]:pb-[var(--safe-bottom)]",
          "max-md:data-[side=left]:max-w-[calc(100vw-2rem)] max-md:data-[side=right]:max-w-[calc(100vw-2rem)]",
          "data-[side=bottom]:data-ending-style:translate-y-[2.5rem] data-[side=bottom]:data-starting-style:translate-y-[2.5rem]",
          "data-[side=left]:data-ending-style:translate-x-[-2.5rem] data-[side=left]:data-starting-style:translate-x-[-2.5rem]",
          "data-[side=top]:data-ending-style:translate-y-[-2.5rem] data-[side=top]:data-starting-style:translate-y-[-2.5rem]",
          side === "right"
            ? "sg-drawer"
            : "transition duration-200 ease-in-out data-ending-style:opacity-0 data-starting-style:opacity-0",
          className
        )}
        {...props}
      >
        {children}
        {showCloseButton && (
          <SheetPrimitive.Close
            data-slot="sheet-close"
            render={
              <Button
                variant="ghost"
                title={t("close")}
                className={cn("absolute top-3 right-3", side !== "bottom" && "max-md:top-[calc(var(--safe-top)+0.75rem)]")}
                size="icon-sm"
              />
            }
          >
            <XIcon
            />
            <span className="sr-only">{t("close")}</span>
          </SheetPrimitive.Close>
        )}
      </SheetPrimitive.Popup>
    </SheetPortal>
  )
}

function SheetHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-header"
      className={cn("flex shrink-0 flex-col gap-0.5 border-b px-5 py-4 pr-12", className)}
      {...props}
    />
  )
}

function SheetBody({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-body"
      className={cn(
        "relative min-h-0 flex-1 overflow-y-auto px-5 py-4 [scrollbar-gutter:stable]",
        className
      )}
      {...props}
    />
  )
}

function SheetFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-footer"
      className={cn("mt-auto flex shrink-0 items-center justify-end gap-2 border-t bg-muted/50 px-5 py-3", className)}
      {...props}
    />
  )
}

function SheetTitle({ className, ...props }: SheetPrimitive.Title.Props) {
  return (
    <SheetPrimitive.Title
      data-slot="sheet-title"
      className={cn(
        "text-base font-medium text-foreground",
        className
      )}
      {...props}
    />
  )
}

function SheetDescription({
  className,
  ...props
}: SheetPrimitive.Description.Props) {
  return (
    <SheetPrimitive.Description
      data-slot="sheet-description"
      className={cn("text-sm text-muted-foreground", className)}
      {...props}
    />
  )
}

export {
  Sheet,
  SheetBody,
  SheetTrigger,
  SheetClose,
  SheetContent,
  SheetHeader,
  SheetFooter,
  SheetTitle,
  SheetDescription,
}
