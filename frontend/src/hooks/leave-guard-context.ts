import { createContext } from "react";

export interface LeaveGuardOptions {
  scope?: string;
  dirty: boolean;
  saving?: boolean;
  /** 无法单独保存的草稿传 null，离开时只可继续编辑或放弃。 */
  save: (() => Promise<boolean>) | null;
  discard?: () => void;
  title?: string;
  saveLabel?: string;
  allowNavigation?: (to: string) => boolean;
}

export type LeaveAction = () => void | Promise<boolean>;

export interface ConfirmLeaveOptions {
  to?: string;
  scope?: string;
  saveLabel?: string;
}

export interface RegisteredLeaveGuardUnit extends LeaveGuardOptions {
  setDiscarding: (discarding: boolean) => void;
}

export interface LeaveGuardRegistry {
  register: (id: string, unit: RegisteredLeaveGuardUnit) => () => void;
  confirmLeave: (proceed: LeaveAction, options?: ConfirmLeaveOptions) => void;
}

export const LeaveGuardContext = createContext<LeaveGuardRegistry | null>(null);
