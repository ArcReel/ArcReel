import {
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Router, useLocation, useSearch, type AroundNavHandler } from "wouter";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  LeaveGuardContext,
  type ConfirmLeaveOptions,
  type LeaveAction,
  type LeaveGuardOptions,
  type LeaveGuardRegistry,
  type RegisteredLeaveGuardUnit as RegisteredUnit,
} from "@/hooks/leave-guard-context";

export type { ConfirmLeaveOptions, LeaveAction, LeaveGuardOptions };

interface LeaveRequest extends ConfirmLeaveOptions {
  unitIds: string[];
  canSave: boolean;
  title?: string;
  proceed: LeaveAction;
}

interface RequestLeaveOptions extends ConfirmLeaveOptions {
  fromHistory?: boolean;
}

interface PendingLeave {
  proceed: LeaveAction;
  options: RequestLeaveOptions;
  gen: number;
}

function isPromise(value: unknown): value is Promise<boolean> {
  return typeof (value as Promise<boolean> | undefined)?.then === "function";
}

export function useLeaveGuard({ scope, dirty, saving, save, discard, title, saveLabel, allowNavigation }: LeaveGuardOptions): boolean {
  const registry = useContext(LeaveGuardContext);
  const id = useId();
  const [discarding, setDiscarding] = useState(false);
  useEffect(() => {
    if (!registry) return;
    return registry.register(id, { scope, dirty, saving, save, discard, title, saveLabel, allowNavigation, setDiscarding });
  }, [registry, id, scope, dirty, saving, save, discard, title, saveLabel, allowNavigation]);
  return discarding;
}

export function useConfirmLeave(): (proceed: LeaveAction, options?: ConfirmLeaveOptions) => void {
  const registry = useContext(LeaveGuardContext);
  return useCallback(
    (proceed: LeaveAction, options?: ConfirmLeaveOptions) => {
      if (registry) registry.confirmLeave(proceed, options);
      else void proceed();
    },
    [registry],
  );
}

function currentUrl(): string {
  return window.location.pathname + window.location.search + window.location.hash;
}

function isSameLocation(to: string, here: string): boolean {
  const current = new URL(here, "http://leave-guard.invalid");
  const target = new URL(to, current);
  current.searchParams.sort();
  target.searchParams.sort();
  return target.pathname === current.pathname && target.search === current.search;
}

export function LeaveGuardProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation("common");
  const [path] = useLocation();
  const search = useSearch();
  const hereRef = useRef("");
  useLayoutEffect(() => {
    hereRef.current = search ? `${path}?${search}` : path;
  }, [path, search]);
  const unitsRef = useRef(new Map<string, RegisteredUnit>());
  const passingRef = useRef(false);
  const settlingRef = useRef(new Map<string, number>());
  const pendingLeaveRef = useRef<PendingLeave | null>(null);
  const requestGenRef = useRef(0);
  const [request, setRequest] = useState<LeaveRequest | null>(null);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);

  const leavingUnits = useCallback(
    (to?: string) => [...unitsRef.current].filter(([, unit]) => !(to !== undefined && unit.allowNavigation?.(to))),
    [],
  );

  const needsProtection = useCallback(
    (to?: string) => leavingUnits(to).some(([, unit]) => unit.dirty || unit.saving),
    [leavingUnits],
  );

  const pass = useCallback((proceed: LeaveAction, discardIds: readonly string[] = []) => {
    const units = () => discardIds.flatMap((id) => unitsRef.current.get(id) ?? []);
    const affected = units();
    let result: void | Promise<boolean>;
    passingRef.current = true;
    try {
      result = proceed();
    } catch (err) {
      for (const unit of affected) unit.discard?.();
      throw err;
    } finally {
      passingRef.current = false;
    }
    if (!isPromise(result)) {
      for (const unit of affected) unit.discard?.();
      return;
    }
    const settling = settlingRef.current;
    for (const id of discardIds) settling.set(id, (settling.get(id) ?? 0) + 1);
    for (const unit of affected) unit.setDiscarding(true);
    const settle = (succeeded: boolean) => {
      for (const id of discardIds) {
        const count = (settling.get(id) ?? 1) - 1;
        if (count > 0) settling.set(id, count);
        else settling.delete(id);
      }
      for (const unit of units()) {
        unit.setDiscarding(false);
        if (succeeded) unit.discard?.();
      }
    };
    void result.then(
      (succeeded) => settle(succeeded),
      (err: unknown) => {
        settle(false);
        throw err;
      },
    );
  }, []);

  const evaluateLeave = useCallback(
    (proceed: LeaveAction, options: RequestLeaveOptions, gen: number) => {
      if (gen !== requestGenRef.current) return;
      if (passingRef.current) {
        void proceed();
        return;
      }
      const units = leavingUnits(options.to).filter(
        ([id, unit]) =>
          (options.scope === undefined || unit.scope === options.scope) &&
          (options.fromHistory || !settlingRef.current.has(id)),
      );
      if (units.some(([, unit]) => unit.saving)) {
        pendingLeaveRef.current = { proceed, options, gen };
        return;
      }
      const unitIds = units.flatMap(([id, unit]) => (unit.dirty ? [id] : []));
      if (unitIds.length === 0) {
        void proceed();
        return;
      }
      const singleUnit = unitIds.length === 1 ? unitsRef.current.get(unitIds[0]) : undefined;
      const canSave = units.every(([, unit]) => !unit.dirty || unit.save !== null);
      setRequest({ unitIds, canSave, title: singleUnit?.title, proceed, saveLabel: options.saveLabel ?? singleUnit?.saveLabel });
      setOpen(true);
    },
    [leavingUnits],
  );

  const requestLeave = useCallback(
    (proceed: LeaveAction, options: RequestLeaveOptions = {}) => {
      pendingLeaveRef.current = null;
      const gen = ++requestGenRef.current;
      evaluateLeave(proceed, options, gen);
    },
    [evaluateLeave],
  );

  const registry = useMemo<LeaveGuardRegistry>(() => {
    const retryPendingLeave = () => {
      const pending = pendingLeaveRef.current;
      if (!pending) return;
      pendingLeaveRef.current = null;
      queueMicrotask(() => evaluateLeave(pending.proceed, pending.options, pending.gen));
    };
    return {
      register: (id, unit) => {
        unitsRef.current.set(id, unit);
        retryPendingLeave();
        return () => {
          unitsRef.current.delete(id);
          retryPendingLeave();
        };
      },
      confirmLeave: (proceed, options) => requestLeave(proceed, options),
    };
  }, [evaluateLeave, requestLeave]);

  const aroundNav = useCallback<AroundNavHandler>(
    (go, to, options) => {
      const navigate = () => go(to, options);
      if (isSameLocation(to, hereRef.current)) navigate();
      else requestLeave(navigate, { to });
    },
    [requestLeave],
  );

  // 先于 wouter 的位置订阅（子组件的 passive effect）登记，并在捕获阶段监听，
  // 保证有未保存修改时 wouter 收不到这次 popstate。
  useLayoutEffect(() => {
    // 优先使用浏览器的历史位置。旧浏览器通过 wouter 的写入事件给同页历史编号，
    // 保留路由携带的 state，replaceState 不占用新位置。
    const snapshot = () => ({ url: currentUrl(), state: window.history.state as unknown });
    const index = (): number | undefined => {
      if (window.navigation?.currentEntry) return window.navigation.currentEntry.index;
      const state: unknown = window.history.state;
      if (state && typeof state === "object" && "arcreelIndex" in state && typeof state.arcreelIndex === "number") {
        return state.arcreelIndex;
      }
    };
    let position = index() ?? 0;
    let previous = snapshot();
    const trackWrite = (event?: Event) => {
      previous = snapshot();
      if (window.navigation?.currentEntry) {
        position = window.navigation.currentEntry.index;
        return;
      }
      if (event?.type === "pushState") position++;
      if (index() !== position) {
        window.history.replaceState({ ...window.history.state, arcreelIndex: position }, "");
      }
    };
    trackWrite();

    let restoring: (() => void) | null = null;
    let releasing = false;
    const onPopState = (event: PopStateEvent) => {
      if (restoring) {
        event.stopImmediatePropagation();
        const restored = restoring;
        restoring = null;
        restored();
        return;
      }
      const target = currentUrl();
      const next = index();
      if (releasing || passingRef.current || !needsProtection(target)) {
        releasing = false;
        position = next ?? position - 1;
        trackWrite();
        return;
      }

      event.stopImmediatePropagation();
      const confirmTraversal = (delta: number) => requestLeave(
        () => {
          releasing = true;
          window.history.go(delta);
        },
        { to: target, fromHistory: true },
      );
      // 旧浏览器遇到挂载守卫前的无编号记录时，无法推断移动距离。
      if (next === undefined || next === position) {
        window.history.pushState(previous.state, "", previous.url);
        confirmTraversal(-1);
        return;
      }
      // popstate 到达时地址已经改变。反向移动相同步数，等恢复完成再询问，
      // 避免 pushState 截断前进记录，也避免保存已结束时立即重放与恢复相撞。
      const delta = next - position;
      restoring = () => confirmTraversal(delta);
      window.history.go(-delta);
    };
    window.addEventListener("pushState", trackWrite, true);
    window.addEventListener("replaceState", trackWrite, true);
    window.addEventListener("popstate", onPopState, true);
    return () => {
      window.removeEventListener("pushState", trackWrite, true);
      window.removeEventListener("replaceState", trackWrite, true);
      window.removeEventListener("popstate", onPopState, true);
    };
  }, [needsProtection, requestLeave]);

  useEffect(() => {
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (needsProtection()) event.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [needsProtection]);

  const discardAll = () => {
    if (!request) return;
    setOpen(false);
    pass(request.proceed, request.unitIds);
  };

  const saveAll = async () => {
    if (!request) return;
    setSaving(true);
    let saved = true;
    try {
      for (const id of request.unitIds) {
        const unit = unitsRef.current.get(id);
        if (unit && !(await unit.save?.())) {
          saved = false;
          break;
        }
      }
    } finally {
      setSaving(false);
      setOpen(false);
    }
    if (saved) pass(request.proceed);
  };

  return (
    <LeaveGuardContext.Provider value={registry}>
      <Router aroundNav={aroundNav}>{children}</Router>
      <AlertDialog
        open={open}
        onOpenChange={(next) => {
          if (!next && !saving) setOpen(false);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{request?.title ?? t("unsaved_changes")}</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogBody tabIndex={0} role="region" aria-label={request?.title ?? t("unsaved_changes")}>
            <AlertDialogDescription>{t("leave_dialog_description")}</AlertDialogDescription>
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={saving}>{t("keep_editing")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={saving} onClick={discardAll}>
              {t("discard_changes")}
            </AlertDialogAction>
            {request?.canSave && (
              <AlertDialogAction disabled={saving} onClick={() => void saveAll()}>
                {saving ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
                {request.saveLabel ?? t("save_and_leave")}
              </AlertDialogAction>
            )}
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </LeaveGuardContext.Provider>
  );
}
