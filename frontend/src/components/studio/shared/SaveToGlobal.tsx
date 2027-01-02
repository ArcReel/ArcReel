import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Ellipsis, LibraryBig } from "lucide-react";
import { create } from "zustand";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { errMsg } from "@/utils/async";
import { invalidateGalleryCache } from "../navigation-cache";

// Menu items unmount on close. Keep the operation until a response confirms the save.
const useSaves = create(() => new Map<string, { id: string; pending: boolean }>());

interface SaveProps {
  project: string;
  resource: string;
  id: string;
  version?: number | null;
  media?: string;
  variant?: "menu" | "popover" | "button" | "compact";
  close?: () => void;
}

export function SaveToGlobal({ project, resource, id, version, media, variant = "menu", close }: SaveProps) {
  const { t } = useTranslation("dashboard");
  const session = useAuthStore(s => s.sessionVersion);
  const key = JSON.stringify([session, project, resource, id, version]);
  const pending = useSaves(s => s.get(key)?.pending);
  const label = t("mat_save_global");
  const save = async () => {
    const previous = useSaves.getState().get(key);
    if (previous?.pending) return;
    const operation_id = previous?.id ?? Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
    useSaves.setState(s => new Map(s).set(key, { id: operation_id, pending: true }), true);
    close?.();
    const toast = useAppStore.getState().pushToast;
    try {
      await materialsApi.saveToGlobal(project, { resource_type: resource, resource_id: id, version, operation_id });
      useSaves.setState(s => {
        const next = new Map(s);
        next.delete(key);
        return next;
      }, true);
      invalidateGalleryCache(session);
      toast(t("mat_saved_global"), "success");
    } catch (error) {
      useSaves.setState(s => new Map(s).set(key, { id: operation_id, pending: false }), true);
      toast(errMsg(error), "error");
    }
  };
  const props = { disabled: pending, onClick: () => void save() };
  if (variant === "menu") return (
    <DropdownMenuItem {...props}>
      <LibraryBig aria-hidden />{media ? label + " · " + media : label}
    </DropdownMenuItem>
  );
  const compact = variant === "compact";
  const popover = variant === "popover";
  return (
    <Button {...props} variant="ghost" size={compact ? "icon-sm" : popover ? "default" : "xs"}
      className={popover ? "justify-start" : undefined} title={label} aria-label={version && !popover ? label + " · v" + version : label}>
      {!popover && <LibraryBig aria-hidden />}{!compact && label}
    </Button>
  );
}

export function MaterialMenu({ name, className, children }: { name: string; className?: string; children: ReactNode }) {
  const { t } = useTranslation("dashboard");
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" className={className} />}
        aria-label={t("mat_actions") + " · " + name}>
        <Ellipsis aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-auto">{children}</DropdownMenuContent>
    </DropdownMenu>
  );
}
