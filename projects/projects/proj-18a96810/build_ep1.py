#!/usr/bin/env python3
"""Build Episode 1 animated storyboard video from generated keyframes and speech."""

import json
import math
import os
import subprocess
from pathlib import Path

import imageio_ffmpeg
from PIL import Image

ROOT = Path(__file__).resolve().parent
SCRIPT_PATH = ROOT / "scripts" / "episode_1.json"
STORYBOARD_DIR = ROOT / "storyboards"
AUDIO_DIR = ROOT / "audio" / "ep1"
VIDEO_DIR = ROOT / "videos" / "episode_1"
OUTPUT_DIR = ROOT / "outputs"

VIDEO_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
FPS = 24
W, H = 1080, 1920


def get_audio_duration(path: Path) -> float:
    """Parse duration from ffmpeg -i stderr."""
    res = subprocess.run(
        [FFMPEG, "-i", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    for line in res.stderr.splitlines():
        if "Duration:" in line:
            part = line.split("Duration:")[1].split(",")[0].strip()
            hh, mm, ss = part.split(":")
            return int(hh) * 3600 + int(mm) * 60 + float(ss)
    return 2.0


def fmt_srt_time(seconds: float) -> str:
    ms = int(round((seconds - math.floor(seconds)) * 1000))
    total = int(math.floor(seconds))
    if ms >= 1000:
        ms -= 1000
        total += 1
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def prepare_image(src: Path, dst: Path) -> None:
    """Convert image to RGB and resize/center-crop to 1440x2560 for smooth zoompan."""
    im = Image.open(src).convert("RGB")
    tw, th = 1440, 2560
    src_ratio = im.width / im.height
    dst_ratio = tw / th
    if src_ratio > dst_ratio:
        new_h = th
        new_w = int(round(th * src_ratio))
    else:
        new_w = tw
        new_h = int(round(tw / src_ratio))
    im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = (new_w - tw) // 2
    top = (new_h - th) // 2
    im = im.crop((left, top, left + tw, top + th))
    im.save(dst, "JPEG", quality=92)


def zoompan_filter(idx: int, frames: int) -> str:
    """Return a subtle, varied Ken Burns zoompan filter for each shot."""
    mode = idx % 4
    if mode == 0:
        # Gentle zoom in toward center
        return (
            f"zoompan=z='min(zoom+0.0008,1.12)'"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={frames}:s={W}x{H}:fps={FPS}"
        )
    elif mode == 1:
        # Gentle zoom out from center
        return (
            f"zoompan=z='if(lte(zoom,1.0),1.12,max(1.001,zoom-0.0008))'"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={frames}:s={W}x{H}:fps={FPS}"
        )
    elif mode == 2:
        # Slow pan down with slight zoom
        return (
            f"zoompan=z='1.08'"
            f":x='iw/2-(iw/zoom/2)'"
            f":y='(ih-ih/zoom)*(on/{max(frames - 1, 1)})'"
            f":d={frames}:s={W}x{H}:fps={FPS}"
        )
    else:
        # Slow pan up with slight zoom
        return (
            f"zoompan=z='1.08'"
            f":x='iw/2-(iw/zoom/2)'"
            f":y='(ih-ih/zoom)*(1-on/{max(frames - 1, 1)})'"
            f":d={frames}:s={W}x{H}:fps={FPS}"
        )


def build_shot_video(
    idx: int,
    scene: dict,
    tmp_dir: Path,
    t_offset: float,
    srt_entries: list,
) -> Path:
    sid = scene["scene_id"]
    dur = float(scene.get("duration_seconds", 6))
    frames = max(int(round(dur * FPS)), 1)
    src_img = STORYBOARD_DIR / f"scene_{sid}.png"
    prep_img = tmp_dir / f"{sid}.jpg"
    prepare_image(src_img, prep_img)

    # Collect audio utterances for this shot
    utts = scene.get("utterances", [])
    audio_clips = []
    cur = 0.4  # small lead-in pause
    for u_idx, u in enumerate(utts):
        mp3 = AUDIO_DIR / f"{sid}_{u_idx}.mp3"
        if mp3.exists():
            a_dur = get_audio_duration(mp3)
            audio_clips.append((mp3, cur, a_dur, u.get("speaker", ""), u.get("text", "")))
            srt_entries.append(
                (t_offset + cur, t_offset + min(cur + a_dur, dur - 0.1), u.get("speaker", ""), u.get("text", ""))
            )
            cur += a_dur + 0.5

    # Ensure shot duration covers all audio clips if needed
    if audio_clips:
        last_end = audio_clips[-1][1] + audio_clips[-1][2] + 0.4
        if last_end > dur:
            dur = last_end
            frames = max(int(round(dur * FPS)), 1)

    out_mp4 = VIDEO_DIR / f"scene_{sid}.mp4"
    zp = zoompan_filter(idx, frames)
    vf = f"{zp},fade=t=in:st=0:d=0.2,fade=t=out:st={max(dur - 0.2, 0):.3f}:d=0.2,format=yuv420p"

    cmd = [FFMPEG, "-y", "-i", str(prep_img)]
    if not audio_clips:
        # Silent stereo audio track
        cmd += [
            "-f", "lavfi", "-t", f"{dur:.3f}",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(out_mp4),
        ]
    else:
        for mp3, _, _, _, _ in audio_clips:
            cmd += ["-i", str(mp3)]
        # Build filter_complex to delay & mix all audio clips onto a silent base
        filter_parts = [f"[0:v]{vf}[vout]"]
        mix_inputs = []
        for i, (_, delay_s, _, _, _) in enumerate(audio_clips, start=1):
            delay_ms = int(round(delay_s * 1000))
            filter_parts.append(
                f"[{i}:a]aresample=44100,aformat=channel_layouts=stereo,"
                f"adelay={delay_ms}|{delay_ms},apad=whole_dur={dur:.3f}[a{i}]"
            )
            mix_inputs.append(f"[a{i}]")
        if len(mix_inputs) == 1:
            filter_parts.append(f"{mix_inputs[0]}atrim=0:{dur:.3f}[aout]")
        else:
            joined = "".join(mix_inputs)
            filter_parts.append(
                f"{joined}amix=inputs={len(mix_inputs)}:duration=longest:normalize=0,"
                f"atrim=0:{dur:.3f}[aout]"
            )
        cmd += [
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-t", f"{dur:.3f}",
            str(out_mp4),
        ]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed on {sid}:\n{res.stderr[-1500:]}")
    print(f"[{idx+1:02d}/26] Built {out_mp4.name} ({dur:.2f}s, {len(audio_clips)} audio)")
    return out_mp4, dur


def main() -> None:
    with open(SCRIPT_PATH, encoding="utf-8") as f:
        data = json.load(f)
    scenes = data["scenes"]

    tmp_dir = VIDEO_DIR / "_tmp_frames"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    clip_paths = []
    srt_entries = []
    t_offset = 0.0

    for idx, scene in enumerate(scenes):
        out_mp4, dur = build_shot_video(idx, scene, tmp_dir, t_offset, srt_entries)
        clip_paths.append(out_mp4)
        t_offset += dur

    # Write concat list
    concat_file = tmp_dir / "concat.txt"
    with open(concat_file, "w", encoding="utf-8") as f:
        for p in clip_paths:
            f.write(f"file '{p.resolve()}'\n")

    # Concatenate into final video
    final_mp4 = OUTPUT_DIR / "episode_1_final.mp4"
    cmd = [
        FFMPEG, "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-c", "copy",
        "-movflags", "+faststart",
        str(final_mp4),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Concat failed:\n{res.stderr[-1500:]}")

    # Write SRT subtitles
    srt_path = OUTPUT_DIR / "episode_1.srt"
    with open(srt_path, "w", encoding="utf-8") as f:
        for i, (st, en, sp, text) in enumerate(srt_entries, start=1):
            f.write(f"{i}\n{fmt_srt_time(st)} --> {fmt_srt_time(en)}\n{sp}：{text}\n\n")

    size_mb = final_mp4.stat().st_size / (1024 * 1024)
    print(f"\nDONE! Final video: {final_mp4} ({size_mb:.2f} MB, {t_offset:.1f}s)")
    print(f"Subtitles: {srt_path} ({len(srt_entries)} lines)")


if __name__ == "__main__":
    main()
