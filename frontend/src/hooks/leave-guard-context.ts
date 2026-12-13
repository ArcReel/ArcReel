import { createContext } from "react";

export interface LeaveGuardOptions {
  scope?: string;
  dirty: boolean;
  saving?: boolean;
  save: () => Promise<boolean>;
  discard?: () => void;
  title?: string;
  saveLabel?: string;
  allowNavigation?: (to: string) => boolean;
}

export type LeaveAction = () => void | Promise<boolean>;

export interface ConfirmLeaveOptions {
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
