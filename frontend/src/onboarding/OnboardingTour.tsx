import { useEffect } from "react";
import { useLocation } from "wouter";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { useAuthStore } from "@/stores/auth-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { lazyNamed } from "@/utils/lazy-component";
import { onboardingSurface } from "./milestones";

const OnboardingChecklist = lazyNamed(() => import("./OnboardingChecklist"), "OnboardingChecklist");

export function OnboardingTour() {
  const [path] = useLocation();
  const authenticated = useAuthStore((s) => s.isAuthenticated);
  const surface = authenticated ? onboardingSurface(path) : null;
  const seen = useOnboardingStore((s) => s.seen);
  const active = useOnboardingStore((s) => s.active);
  const loadStatus = useOnboardingStore((s) => s.loadStatus);

  useEffect(() => {
    if (!authenticated || seen !== null) return;
    const controller = new AbortController();
    void loadStatus({ signal: controller.signal });
    return () => controller.abort();
  }, [authenticated, loadStatus, seen]);

  if (!surface || (!active && seen !== false)) return null;
  return (
    <LazyBoundary variant="none">
      <OnboardingChecklist surface={surface} />
    </LazyBoundary>
  );
}
