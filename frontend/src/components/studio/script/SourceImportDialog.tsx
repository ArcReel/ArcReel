import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export default function SourceImportDialog({ file, episode, price, confirm, close }: {
  file: File; episode?: number; price: string; confirm: () => void; close: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(true);
  return <Dialog open={open} onOpenChange={setOpen} onOpenChangeComplete={visible => { if (!visible) close(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{t(episode ? "source_episode" : "source_append")}</DialogTitle>
        <DialogDescription className="wrap-anywhere">{file.name} · {Math.ceil(file.size / 1024)} KB</DialogDescription>
      </DialogHeader>
      <DialogBody><p>{episode ? t("source_impact", { episode }) : t("source_book_impact")}</p>
        {price && <p className="mt-2 text-muted-foreground">{t("source_story")}{price}</p>}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={() => setOpen(false)}>{t("common:cancel")}</Button>
        <Button onClick={() => { setOpen(false); confirm(); }}>{t("source_confirm")}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
