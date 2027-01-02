import { lazyNamed } from "@/utils/lazy-component";

export const NotFoundPage = lazyNamed(() => import("@/components/studio/auth/NotFoundPage"), "NotFoundPage");
