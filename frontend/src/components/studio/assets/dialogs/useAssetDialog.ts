import { useState } from "react";

export interface AssetDialogControl {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onOpenChangeComplete?: (open: boolean) => void;
}

// 菜单只挂载选中的弹窗。关闭时先让 Base UI 完成退场，再释放表单和懒加载内容。
export function useAssetDialog<T extends string>() {
  const [dialog, setDialog] = useState<T | null>(null);
  const [open, setOpen] = useState(false);
  const showDialog = (key: T) => {
    setDialog(key);
    setOpen(true);
  };
  const control: AssetDialogControl = {
    open,
    onOpenChange: setOpen,
    onOpenChangeComplete: (visible) => {
      if (!visible) setDialog(null);
    },
  };
  return { dialog, showDialog, control };
}
