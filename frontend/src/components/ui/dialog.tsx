import * as React from "react"
import { Dialog as DialogPrimitive } from "@base-ui/react/dialog"
import { cn } from "cn"

import { Button } from "@/components/ui/button"
import { useOverlayChrome } from "./use-overlay-chrome"
import { XIcon } from "lucide-react"
import { useTranslation } from "react-i18next"

function Dialog({ ...props }: DialogPrimitive.Root.Props) {
  return <DialogPrimitive.Root data-slot="dialog" {...props} />
}

function DialogTrigger({ ...props }: DialogPrimitive.Trigger.Props) {
  return <DialogPrimitive.Trigger data-slot="dialog-trigger" {...props} />
}

function DialogPortal({ ...props }: DialogPrimitive.Portal.Props) {
  return <DialogPrimitive.Portal data-slot="dialog-portal" {...props} />
}

function DialogClose({ ...props }: DialogPrimitive.Close.Props) {
  return <DialogPrimitive.Close data-slot="dialog-close" {...props} />
}

function DialogOverlay({
  className,
  ...props
}: DialogPrimitive.Backdrop.Props) {
  return (
    <DialogPrimitive.Backdrop
      data-slot="dialog-overlay"
      className={cn(
        "fixed inset-0 isolate z-overlay bg-scrim transition-opacity duration-150 ease-out starting:opacity-0 data-[starting-style]:opacity-0 data-[ending-style]:opacity-0 data-[ending-style]:duration-135 data-[ending-style]:ease-[cubic-bezier(.4,0,1,1)]",
        className
      )}
      {...props}
    />
  )
}

function DialogContent({
  className,
  style,
  children,
  size = "default",
  showCloseButton = true,
  ...props
}: DialogPrimitive.Popup.Props & {
  size?: "sm" | "default" | "lg" | "xl" | "wizard" | "viewer"
  showCloseButton?: boolean
}) {
  const { t } = useTranslation("common")
  const chromeStyle = useOverlayChrome()
  return (
    <DialogPortal>
      <DialogOverlay style={chromeStyle} />
      <DialogPrimitive.Popup
        data-slot="dialog-content"
        style={
          chromeStyle
            ? typeof style === "function"
              ? (state) => ({ ...chromeStyle, ...style(state) })
              : { ...chromeStyle, ...style }
            : style
        }
        render={(props, state) => <div {...props} inert={!state.open || props.inert} />}
        data-size={size}
        className={cn(
          "fixed top-[calc(50%+var(--desktop-chrome-top,0px)/2)] left-1/2 z-overlay flex max-h-[calc(100dvh-var(--desktop-chrome-top,0px)-2rem)] w-[calc(100%-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-xl bg-popover text-sm text-popover-foreground shadow-overlay sg-popup origin-center outline-none data-closed:pointer-events-none data-[size=default]:max-w-lg data-[size=lg]:max-w-2xl data-[size=sm]:max-w-sm data-[size=xl]:max-w-4xl data-[size=wizard]:h-[min(760px,calc(100dvh-var(--desktop-chrome-top,0px)-48px))] data-[size=wizard]:max-w-180 data-[size=viewer]:h-[calc(100dvh-var(--desktop-chrome-top,0px)-2rem)]",
          "max-sm:w-[calc(100%-1rem)] max-sm:max-h-[calc(100dvh-1rem)] max-sm:data-[size=wizard]:h-[min(760px,calc(100dvh-1.5rem))]",
          className
        )}
        {...props}
      >
        {children}
        {showCloseButton && (
          <DialogPrimitive.Close
            data-slot="dialog-close"
            render={
              <Button
                variant="ghost"
                title={t("close")}
                className="absolute top-3 right-3"
                size="icon-sm"
              />
            }
          >
            <XIcon
            />
            <span className="sr-only">{t("close")}</span>
          </DialogPrimitive.Close>
        )}
      </DialogPrimitive.Popup>
    </DialogPortal>
  )
}

function DialogHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-header"
      className={cn("flex shrink-0 flex-col gap-1.5 border-b pl-4 sm:pl-5 py-4 pr-12", className)}
      {...props}
    />
  )
}

function DialogBody({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-body"
      className={cn(
        "relative min-h-0 flex-1 overflow-y-auto px-[var(--dialog-px,1.25rem)] max-sm:[--dialog-px:1rem] py-4 [scrollbar-gutter:stable]",
        className
      )}
      {...props}
    />
  )
}

function DialogFooter({
  className,
  showCloseButton = false,
  children,
  ...props
}: React.ComponentProps<"div"> & {
  showCloseButton?: boolean
}) {
  const { t } = useTranslation("common")
  return (
    <div
      data-slot="dialog-footer"
      className={cn(
        "flex shrink-0 items-center justify-end gap-2 border-t bg-muted/50 px-4 sm:px-5 py-3 max-sm:pb-[max(0.75rem,var(--safe-bottom))]",
        className
      )}
      {...props}
    >
      {children}
      {showCloseButton && (
        <DialogPrimitive.Close render={<Button variant="outline" />}>
          {t("close")}
        </DialogPrimitive.Close>
      )}
    </div>
  )
}

function DialogTitle({ className, ...props }: DialogPrimitive.Title.Props) {
  return (
    <DialogPrimitive.Title
      data-slot="dialog-title"
      className={cn(
        "text-base leading-snug font-medium",
        className
      )}
      {...props}
    />
  )
}

function DialogDescription({
  className,
  ...props
}: DialogPrimitive.Description.Props) {
  return (
    <DialogPrimitive.Description
      data-slot="dialog-description"
      className={cn(
        "text-sm text-muted-foreground *:[a]:underline *:[a]:underline-offset-3 *:[a]:hover:text-foreground",
        className
      )}
      {...props}
    />
  )
}

export {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogOverlay,
  DialogPortal,
  DialogTitle,
  DialogTrigger,
}
