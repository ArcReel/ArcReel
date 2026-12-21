import { useEffect, useState } from "react";
import { Download, ExternalLink } from "lucide-react";
import { useTranslation } from "react-i18next";
import { providersApi } from "@/api/providers";
import { skillsApi } from "@/api/skills";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { errMsg } from "@/utils/async";

export function SkillShareDialog({ name, project, onClose }: {
  name: string;
  project?: string;
  onClose: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const [check, setCheck] = useState<Awaited<ReturnType<typeof skillsApi.checkShare>>>();
  const [official, setOfficial] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [link, setLink] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    skillsApi.checkShare(project, name, signal).then(
      (result) => { if (!signal.aborted) setCheck(result); },
      (err: unknown) => { if (!signal.aborted) setError(errMsg(err)); },
    );
    providersApi.getOfficialService({ signal }).then(
      (state) => { if (!signal.aborted) setOfficial(state.available && state.enabled); },
      () => { if (!signal.aborted) setOfficial(false); },
    );
    return () => controller.abort();
  }, [name, project]);

  const share = async (action: "export" | "submit") => {
    if (!check?.digest || check.diagnostics.length || busy) return;
    setError("");
    setBusy(true);
    try {
      if (action === "export") await skillsApi.exportShare(project, name, check.digest);
      else setLink((await skillsApi.submitShare(project, name, check.digest)).pr_url);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{t("market_skill_share")} · {name}</DialogTitle>
        <DialogDescription>{t("market_skill_public")}</DialogDescription>
      </DialogHeader>
      <DialogBody className="space-y-3">
        {!check && !error && <p role="status">{t("market_share_checking")}</p>}
        {check?.diagnostics.map((item, i) => (
          <p key={i} role="alert" className="break-words text-destructive">{item.file} {item.path} · {item.message}</p>
        ))}
        {check?.digest && <>
          <p role="status" className="text-good">{t("market_share_check_passed")}</p>
          <ul className="max-h-48 overflow-auto rounded-lg bg-muted/50 p-3 font-mono text-xs">
            {check.files?.map((file) => <li className="break-all" key={file}>skills/{name}/{file}</li>)}
          </ul>
        </>}
        {error && <p role="alert" className="text-destructive">{error}</p>}
        {link && <a className="inline-flex items-center gap-1 text-primary" href={link} target="_blank" rel="noreferrer">
          {t("market_submission_pr_link")}<ExternalLink className="size-4" aria-hidden />
        </a>}
      </DialogBody>
      <DialogFooter className="flex-wrap">
        <Button disabled={!check?.digest || busy} variant="outline" onClick={() => void share("export")}>
          <Download aria-hidden />{t("market_skill_export")}
        </Button>
        {official && <Button disabled={!check?.digest || busy || !!link} onClick={() => void share("submit")}>
          {t("market_skill_submit")}
        </Button>}
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
