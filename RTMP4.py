import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import requests


def env_str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        return int(float(raw))
    except ValueError:
        return default


QUALITY_MAP = {
    "1": ("1280x720", "720p", 1280, 720),
    "2": ("1920x1080", "1080p", 1920, 1080),
    "3": ("2560x1440", "1440p(2K)", 2560, 1440),
    "4": ("3840x2160", "2160p(4K)", 3840, 2160),
}

RATIO_MAP = {
    "1": (1, 1),
    "2": (4, 5),
    "3": (9, 16),
    "4": (3, 4),
    "5": (4, 3),
}

FPS_MAP = {
    "1": 30,
    "2": 60,
}

SPEED_MAP = {
    "1": 1.0,
    "2": 1.05,
    "3": 1.10,
    "4": 1.25,
    "5": 1.5,
    "6": 0.8,
}


class ByteBuffer:
    """Memory/disk-aware ring buffer for piped source chunks."""

    def __init__(self, cache_dir: Path, use_disk: bool = False, max_mem_bytes: int = 256 * 1024 * 1024):
        self.cache_dir = cache_dir
        self.use_disk = use_disk
        self.max_mem_bytes = max_mem_bytes
        self.mem = deque()
        self.mem_bytes = 0
        self.total_bytes = 0
        self.closed = False
        self.lock = threading.Lock()
        self.disk_file = None
        if self.use_disk:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self.disk_file = open(self.cache_dir / "stream_cache.bin", "w+b")

    def write(self, data: bytes) -> None:
        if not data:
            return
        with self.lock:
            self.total_bytes += len(data)
            if self.use_disk and self.disk_file:
                self.disk_file.seek(0, os.SEEK_END)
                self.disk_file.write(data)
                self.disk_file.flush()
            else:
                self.mem.append(data)
                self.mem_bytes += len(data)
                while self.mem_bytes > self.max_mem_bytes and len(self.mem) > 1:
                    old = self.mem.popleft()
                    self.mem_bytes -= len(old)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            if self.disk_file:
                self.disk_file.close()
                self.disk_file = None


def run_cmd(cmd: list[str], timeout: int = 90) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
    return p.returncode, out.strip()


def preflight_check() -> None:
    print("[PREFLIGHT] Storage & Environment Check:", flush=True)
    usage = shutil.disk_usage("/tmp")
    total_gb = usage.total / (1024**3)
    free_gb = usage.free / (1024**3)
    used_gb = (usage.total - usage.free) / (1024**3)
    print(f"  Temp (/tmp): {used_gb:.2f} / {total_gb:.2f} GB used ({free_gb:.2f} GB free)", flush=True)

    cpu_count = os.cpu_count() or 1
    load1, load5, load15 = os.getloadavg()
    print(f"  CPU Cores: {cpu_count} | Load Avg: {load1:.2f}, {load5:.2f}, {load15:.2f}", flush=True)

    t0 = time.time()
    try:
        r = requests.get("https://speed.cloudflare.com/__down?bytes=5000000", timeout=15, stream=True)
        downloaded = sum(len(chunk) for chunk in r.iter_content(chunk_size=65536) if chunk)
        elapsed = max(time.time() - t0, 0.001)
        mbps = (downloaded * 8) / (elapsed * 1_000_000)
        print(f"  Network Probe: ~{mbps:.1f} Mbps downlink ({downloaded / (1024*1024):.1f} MB in {elapsed:.1f}s)", flush=True)
    except Exception as exc:
        print(f"  Network Probe warning: {exc}", flush=True)


def resolve_yt_url(video_url: str, quality_code: str, cookies_path: Path | None) -> str:
    if not re.match(r"^https?://(www\.)?(youtube\.com|youtu\.be)/", video_url):
        print(f"[SOURCE] Non-YouTube direct URL: {video_url[:90]}", flush=True)
        return video_url

    fmt_map = {
        "1": "bv*[height<=720]+ba/b[height<=720]/b",
        "2": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "3": "bv*[height<=1440]+ba/b[height<=1440]/b",
        "4": "bv*[height<=2160]+ba/b[height<=2160]/b",
        "5": "bv*+ba/b",
    }
    fmt = fmt_map.get(quality_code, "bv*[height<=1080]+ba/b")

    cmd = ["yt-dlp", "-J", "-f", fmt, "--no-playlist"]
    if cookies_path and cookies_path.exists():
        cmd += ["--cookies", str(cookies_path)]
    cmd.append(video_url)

    rc, out = run_cmd(cmd, timeout=90)
    if rc != 0:
        raise RuntimeError(f"yt-dlp failed (rc={rc}): {out[-500:]}")

    info = json.loads(out)
    vfmt = info
    if info.get("requested_formats"):
        vfmt = next(
            (f for f in info["requested_formats"] if f.get("vcodec") != "none"),
            info["requested_formats"][0],
        )

    width = vfmt.get("width", "?")
    height = vfmt.get("height", "?")
    fps = vfmt.get("fps", "?")
    vcodec = vfmt.get("vcodec", "?")
    tbr = vfmt.get("tbr", "?")
    ext = vfmt.get("ext", "?")
    fmt_id = vfmt.get("format_id", "?")
    stream_url = vfmt.get("url") or info.get("url")

    print(
        f"[SOURCE] YouTube Exact Quality: {width}x{height} ({height}p) | {fps}fps | "
        f"codec={vcodec} | bitrate={tbr}kbps | ext={ext} | format_id={fmt_id}",
        flush=True,
    )

    if not stream_url:
        raise RuntimeError("yt-dlp JSON returned no direct stream URL")
    return stream_url


def build_rtmp_targets(stream_mode: str, fb_key: str, yt_key: str) -> list[tuple[str, str]]:
    targets = []
    if stream_mode in ("fb", "both") and fb_key:
        targets.append(("FB", f"rtmps://live-api-s.facebook.com:443/rtmp/{fb_key}"))
    if stream_mode in ("yt", "both") and yt_key:
        targets.append(("YT", f"rtmp://a.rtmp.youtube.com/live2/{yt_key}"))
    return targets


def build_vf_filter(
    out_w: int,
    out_h: int,
    fps: int,
    speed: float,
    ratio_code: str,
    filter_code: str,
    watermark: Path | None,
) -> str:
    filters = []
    if ratio_code in RATIO_MAP:
        rw, rh = RATIO_MAP[ratio_code]
        filters.append(f"crop='min(iw,ih*{rw}/{rh})':'min(ih,iw*{rh}/{rw})'")
    filters.append(
        f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
        f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2"
    )
    filters.append(f"fps={fps}")

    if abs(speed - 1.0) > 1e-3:
        filters.append(f"setpts=PTS/{speed}")

    color_map = {
        "2": "eq=saturation=1.25:contrast=1.08",
        "3": "eq=saturation=1.35:contrast=1.12:gamma=0.95",
        "4": "eq=brightness=-0.04:contrast=1.15:saturation=0.85",
        "5": "eq=contrast=1.1:saturation=1.05",
        "6": "hqdn3d=1.5:1.5:6:6,unsharp=3:3:0.75:3:3:0.0",
    }
    if filter_code in color_map:
        filters.append(color_map[filter_code])

    chain = ",".join(filters)
    if watermark and watermark.exists():
        return f"[0:v]{chain}[vbase];[vbase][1:v]overlay=W-w-24:24[vout]"
    return chain


def build_atempo_chain(speed: float) -> str:
    if abs(speed - 1.0) <= 1e-3:
        return "anull"
    parts = []
    rem = speed
    while rem > 2.0:
        parts.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        parts.append("atempo=0.5")
        rem /= 0.5
    parts.append(f"atempo={rem:.3f}")
    return ",".join(parts)


def stream_target(
    label: str,
    rtmp_url: str,
    input_url: str,
    audio_url: str,
    out_label: str,
    out_w: int,
    out_h: int,
    fps: int,
    bitrate_mbps: int,
    loop_count: int,
    speed: float,
    ratio_code: str,
    filter_code: str,
    watermark: Path | None,
) -> int:
    maxrate = bitrate_mbps * 1000
    bufsize = bitrate_mbps * 2000
    gop = fps * 2

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-stats"]
    if loop_count != 0:
        cmd += ["-stream_loop", "-1" if loop_count == 24 else str(loop_count)]
    cmd += ["-re", "-i", input_url]

    has_audio_override = bool(audio_url)
    if has_audio_override:
        cmd += ["-stream_loop", "-1", "-i", audio_url]

    wm_idx = None
    if watermark and watermark.exists():
        wm_idx = 2 if has_audio_override else 1
        cmd += ["-i", str(watermark)]

    vf = build_vf_filter(out_w, out_h, fps, speed, ratio_code, filter_code, watermark if wm_idx else None)
    if wm_idx is not None:
        af = (
            f"[0:a]{build_atempo_chain(speed)}[aout]"
            if not has_audio_override
            else f"[1:a]{build_atempo_chain(speed)}[aout]"
        )
        cmd += [
            "-filter_complex",
            f"{vf};{af}",
            "-map",
            "[vout]",
            "-map",
            "[aout]",
        ]
    else:
        cmd += ["-vf", vf]
        if abs(speed - 1.0) > 1e-3:
            cmd += ["-af", build_atempo_chain(speed)]

    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-tune",
        "zerolatency",
        "-pix_fmt",
        "yuv420p",
        "-profile:v",
        "high",
        "-level",
        "4.2",
        "-b:v",
        f"{maxrate}k",
        "-maxrate",
        f"{maxrate}k",
        "-bufsize",
        f"{bufsize}k",
        "-g",
        str(gop),
        "-keyint_min",
        str(gop),
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-f",
        "flv",
        "-flvflags",
        "no_duration_filesize",
        rtmp_url,
    ]

    print(f"[{label}] Target Output Lock: {out_label} ({out_w}x{out_h} @ {fps}fps, {bitrate_mbps}Mbps, GOP={gop})", flush=True)
    print(f"[{label}] Connecting to RTMP ingest...", flush=True)

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    last_stat_print = 0.0
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        now = time.time()
        is_stat = "frame=" in line and "time=" in line
        if not is_stat or (now - last_stat_print) >= 5.0:
            print(f"[{label}][FFMPEG] {line}", flush=True)
            last_stat_print = now

    return proc.wait()


def main() -> None:
    video_url = env_str("MANUAL_VIDEO_URL")
    if not video_url:
        print("ERROR: MANUAL_VIDEO_URL is empty", file=sys.stderr)
        sys.exit(1)

    audio_url = env_str("AUDIO_URL")
    stream_mode = env_str("STREAM_MODE", "fb").lower()
    fb_key = env_str("MANUAL_FB_KEY") or env_str("FACEBOOK_STREAM_KEY")
    yt_key = env_str("MANUAL_YT_KEY") or env_str("YOUTUBE_STREAM_KEY")

    dl_q = env_str("DOWNLOAD_QUALITY", "2")
    yt_q = env_str("YT_OUTPUT_QUALITY", "3")
    fb_q = env_str("FB_OUTPUT_QUALITY", "2")
    bitrate = max(1, env_int("BITRATE", 12))
    loop_count = env_int("LOOP_COUNT", 0)
    ratio_code = env_str("RATIO", "1")
    filter_code = env_str("FILTER", "1")
    speed = SPEED_MAP.get(env_str("SPEED", "1"), 1.0)
    fps = FPS_MAP.get(env_str("FPS", "1"), 30)
    gap_min = max(0, env_int("STREAM_GAP_MIN", 1))

    cookies_env = env_str("YOUTUBE_COOKIES")
    cookies_path = Path("cookies.txt")
    if cookies_env:
        cookies_path.write_text(cookies_env, encoding="utf-8")

    watermark = Path("logo.png")

    preflight_check()

    if gap_min > 0:
        print(f"[WAIT] Waiting {gap_min} min before connecting...", flush=True)
        time.sleep(gap_min * 60)

    print(f"[RESOLVE] Fetching source stream (quality_code={dl_q})...", flush=True)
    pipe_url = resolve_yt_url(video_url, dl_q, cookies_path if cookies_path.exists() else None)
    print(f"[PIPE] Live pipe URL: {pipe_url[:90]}...", flush=True)

    targets = build_rtmp_targets(stream_mode, fb_key, yt_key)
    if not targets:
        print("ERROR: No valid stream key found for selected STREAM_MODE", file=sys.stderr)
        sys.exit(1)

    buf = ByteBuffer(Path("/tmp/stream_buf"), use_disk=(loop_count != 0))
    print(f"[BUFFER] Mode: {'disk-cache' if buf.use_disk else 'memory-pipe'}", flush=True)

    threads: list[threading.Thread] = []
    results: dict[str, int] = {}

    for label, rtmp_url in targets:
        q_code = fb_q if label == "FB" else yt_q
        _, out_label, out_w, out_h = QUALITY_MAP.get(q_code, QUALITY_MAP["2"])

        def _worker(lbl=label, url=rtmp_url, o_lbl=out_label, w=out_w, h=out_h) -> None:
            attempt = 0
            max_retries = 3
            while attempt <= max_retries:
                attempt += 1
                rc = stream_target(
                    label=lbl,
                    rtmp_url=url,
                    input_url=pipe_url,
                    audio_url=audio_url,
                    out_label=o_lbl,
                    out_w=w,
                    out_h=h,
                    fps=fps,
                    bitrate_mbps=bitrate,
                    loop_count=loop_count,
                    speed=speed,
                    ratio_code=ratio_code,
                    filter_code=filter_code,
                    watermark=watermark,
                )
                results[lbl] = rc
                if rc == 0 or attempt > max_retries:
                    break
                print(f"[{lbl}] FFmpeg exited with {rc}. Retrying in 5s ({attempt}/{max_retries})...", flush=True)
                time.sleep(5)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        threads.append(t)

    for t in threads:
        t.join()

    buf.close()
    print(f"[DONE] Exit codes: {results}", flush=True)
    if any(rc != 0 for rc in results.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
