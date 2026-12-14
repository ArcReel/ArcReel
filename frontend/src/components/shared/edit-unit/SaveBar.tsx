import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { Button } from "@/components/ui/button";

import { SaveStatus, type EditUnitControls } from "./SaveStatus";

export function SaveBar({ unit, className, saveDisabled }: {
  unit: EditUnitControls;
  className?: string;
  saveDisabled?: boolean;
}) {
  const { t } = useTranslation("common");
  const saving = unit.status === "saving";

  return (
    <div className={cn("flex items-center gap-4", className)}>
      <div className="min-w-0 flex-1">
        <SaveStatus unit={unit} />
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <Button variant="outline" disabled={!unit.dirty || saving} onClick={unit.discard}>
          {t("discard_changes")}
        </Button>
        <Button disabled={!unit.dirty || saving || saveDisabled} onClick={() => void unit.save()}>
          {saving ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
          {t("save")}
        </Button>
      </div>
    </div>
  );
}
