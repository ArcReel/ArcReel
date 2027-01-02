import type { ReactElement } from "react";
import { render } from "@testing-library/react";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";

export function renderGuarded(ui: ReactElement, options: { path?: string; searchPath?: string } = {}) {
  const location = memoryLocation({ path: options.path ?? "/", searchPath: options.searchPath, record: true });
  const result = render(
    <Router hook={location.hook}>
      <LeaveGuardProvider>{ui}</LeaveGuardProvider>
    </Router>,
  );
  return { ...result, location };
}
