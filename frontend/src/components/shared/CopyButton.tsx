import { useTranslation } from "react-i18next";
import { Check, Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";

interface CopyButtonProps {
  text: string;
  label?: string;
  copiedLabel?: string;
  className?: string;
}

export function CopyButton({ text, label, copiedLabel, className }: CopyButtonProps) {
  const { t } = useTranslation("dashboard");
  const { copied, copy } = useCopyFeedback();

  const title = copied
    ? (copiedLabel ?? t("message_copied"))
    : (label ?? t("message_copy"));

  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            variant="ghost"
            size="icon-xs"
            className={className}
            aria-label={title}
            onClick={() => copy(text)}
          />
        }
      >
        {copied ? <Check aria-hidden className="text-primary" /> : <Copy aria-hidden />}
      </TooltipTrigger>
      <TooltipContent>{title}</TooltipContent>
    </Tooltip>
  );
}
