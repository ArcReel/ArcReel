import { execFileSync } from "node:child_process";
import { python } from "./draft";

export const recordVideo = process.env.ARCREEL_DESKTOP_RECORD === "1";

export function transcodeRecording(paths: string[], output: string) {
  const ffmpeg = execFileSync(
    python,
    ["-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
    { encoding: "utf8" },
  ).trim();
  const inputs = paths.flatMap((path) => ["-i", path]);
  if (paths.length > 1) {
    const streams = paths.map((_, i) => "[" + i + ":v]").join("");
    inputs.push("-filter_complex", streams + "concat=n=" + paths.length + ":v=1:a=0");
  }
  execFileSync(ffmpeg, [
    "-loglevel",
    "error",
    "-y",
    ...inputs,
    "-pix_fmt",
    "yuv420p",
    "-vcodec",
    "libx264",
    "-movflags",
    "+faststart",
    output,
  ]);
}
