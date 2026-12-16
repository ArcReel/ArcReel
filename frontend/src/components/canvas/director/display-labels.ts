import type { TFunction } from "i18next";
import type { DirectorCamera } from "@/types/director";

export function cameraLabel(t: TFunction<"dashboard">, camera: Pick<DirectorCamera, "id" | "name">) {
  if (camera.name) return camera.name;
  switch (camera.id) {
    case "wide": return t("director_camera_wide");
    case "shoulder-a": return t("director_camera_shoulder", { side: "A" });
    case "shoulder-b": return t("director_camera_shoulder", { side: "B" });
    default: return camera.id;
  }
}

const colors = [
  "blue", "orange", "green", "red", "yellow", "purple", "pink", "cyan", "crimson", "teal", "gold", "magenta",
] as const;

export function proxyLabel(t: TFunction<"dashboard">, proxy: string) {
  const normalized = proxy.toLowerCase();
  const color = colors.find((name) => name === normalized);
  return color ? t(`director_color_${color}`) : proxy;
}
