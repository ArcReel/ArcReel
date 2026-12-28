import { useLocation } from "wouter";
import { useStudio } from "../studio-context";
import { buildStudioPath, reviewTarget, type StudioSelection } from "../studio-location";

let lastAppLinkId = 0;

export function useReviewTime() {
  const { location } = useStudio();
  const [, navigate] = useLocation();
  return (selection: Extract<StudioSelection, { kind: "shot" | "clip" }>, seconds: number) => {
    const next = { ...location, selection };
    const review = { target: reviewTarget(next), time: String(seconds), video: selection.kind === "shot" };
    lastAppLinkId = Math.max(Date.now(), lastAppLinkId + 1);
    navigate(buildStudioPath({ ...next, review }), { replace: true, state: { appLinkId: lastAppLinkId } });
  };
}
