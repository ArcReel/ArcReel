import { DesktopConnections } from "@/desktop/DesktopConnections";
import { getDesktopHost } from "@/desktop/host";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { LogOut, MoreHorizontal, Settings, UserRound } from "lucide-react";
import { ROUTE_APP_SETTINGS } from "@/app-routes";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button, buttonVariants } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { useAuthStore } from "@/stores/auth-store";

export function AccountRow({ rail, global }: { rail?: boolean; global?: boolean }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const name = useAuthStore((s) => s.username) || t("studio_account_fallback");
  const signedIn = useAuthStore((s) => s.token !== null);
  const confirmLeave = useConfirmLeave();
  const logout = useAuthStore((s) => s.logout);
  const desktop = getDesktopHost();
  const compact = global || rail;
  return (
    <Popover>
      <PopoverTrigger data-testid={global ? "lobby-account" : "studio-account"}
        aria-label={t("studio_lobby_account", { name })}
        className="sg-press flex shrink-0 items-center justify-center gap-2 rounded-xl p-1.5 text-sm transition-transform duration-150 hover:bg-muted">
        <span className="grid size-8 shrink-0 place-items-center rounded-full bg-linear-to-br from-primary to-primary/75 font-semibold text-primary-foreground">
          {rail ? <UserRound aria-hidden className="size-4" /> : Array.from(name)[0]?.toUpperCase()}
        </span>
        {!compact && <><span className="flex-1 truncate text-left">{name}</span><MoreHorizontal aria-hidden className="size-4" /></>}
      </PopoverTrigger>
      <PopoverContent side={global ? "bottom" : "right"} align="end" className="glass-surface w-56 gap-1 rounded-2xl">
        <PopoverTitle className="truncate px-2 py-1">{name}</PopoverTitle>
        {desktop?.capabilities.remoteConnections && <DesktopConnections desktop={desktop} compact />}
        <Link href={ROUTE_APP_SETTINGS} className={buttonVariants({ variant: "ghost", className: "justify-start" })}>
          <Settings aria-hidden />{t("studio_global_settings")}
        </Link>
        {signedIn ? <Button variant="ghost" className="justify-start text-destructive" onClick={() => confirmLeave(logout)}>
          <LogOut aria-hidden />{t("common:logout")}
        </Button> : desktop?.mode !== "local" && <p className="px-2 py-1 text-xs text-muted-foreground">{t("studio_lobby_auth_off")}</p>}
      </PopoverContent>
    </Popover>
  );
}
