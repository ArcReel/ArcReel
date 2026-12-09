import { createContext, useCallback, useContext } from "react";

export interface LeaveGuardOptions {
  scope?: string;
  dirty: boolean;
  saving?: boolean;
  save: () => Promise<boolean>;
  discard?: () => void;
  title?: string;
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
  hasUnsavedChanges: () => boolean;
}

export const LeaveGuardContext = createContext<LeaveGuardRegistry | null>(null);

export function useHasUnsavedChanges(): () => boolean {
  const registry = useContext(LeaveGuardContext);
  return useCallback(() => registry?.hasUnsavedChanges() ?? false, [registry]);
}
