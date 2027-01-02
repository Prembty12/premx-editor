#!/usr/bin/env python3
"""
🎮 MASTER AGENT v37.6 — SMART CACHE (NO DISK FILL FOR LONG VIDEOS)
======================================================================
✅ If Loop = 1: Does NOT save cache to disk (Prevents disk full on long videos).
✅ If Loop > 1: Saves cache for 0% CPU looping.
✅ Original v37.2 ByteBuffer and Logs intact.
"""
import os
import sys
import re
import time
import random
import signal
import subprocess
import threading
import shutil
import tempfile
from urllib.parse import urlparse
from collections import deque
from datetime import datetime, timedelta, timezone

# ═══════════════════════════════════════════════════════════
# LOGGING & UTILS
# ═══════════════════════════════════════════════════════════
def log(msg, end="\n"):
    sys.stderr.write(f"{msg}{end}")
    sys.stderr.flush()

INTERRUPTED = False
def _sigint_handler(signum, frame):
    global INTERRUPTED
    INTERRUPTED = True
    log("\n⚠️ Signal — stopping...")
signal.signal(signal.SIGINT, _sigint_handler)
signal.signal(signal.SIGTERM, _sigint_handler)

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30))

# ═══════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════
STREAM_MODE   = os.getenv("STREAM_MODE", "both").lower().strip()
MANUAL_FB_KEY = os.getenv("MANUAL_FB_KEY", "").strip()
MANUAL_YT_KEY = os.getenv("MANUAL_YT_KEY", "").strip()
SECRET_FB_KEY = (os.getenv("FACEBOOK_STREAM_KEY") or "").strip()
SECRET_YT_KEY = (os.getenv("YOUTUBE_STREAM_KEY") or "").strip()

FACEBOOK_KEY = MANUAL_FB_KEY if MANUAL_FB_KEY else SECRET_FB_KEY
YOUTUBE_KEY  = MANUAL_YT_KEY if MANUAL_YT_KEY else SECRET_YT_KEY

USE_YT = STREAM_MODE in ("yt", "both") and bool(YOUTUBE_KEY)
USE_FB = STREAM_MODE in ("fb", "both") and bool(FACEBOOK_KEY)

MANUAL_VIDEO_URL = os.getenv("MANUAL_VIDEO_URL", "").strip()
AUDIO_URL      = os.getenv("AUDIO_URL", "").strip()
RATIO          = os.getenv("RATIO", "3")
FILTER         = os.getenv("FILTER", "2")
FPS_OPT        = os.getenv("FPS", "1")
BITRATE_REQ    = int(os.getenv("BITRATE", "8"))
STREAM_GAP_MIN = int(os.getenv("STREAM_GAP_MIN", "2"))
META_ARTIST    = os.getenv("META_ARTIST", "PremxGamer")
VIDEO_QUALITY  = os.getenv("VIDEO_QUALITY", "2K").upper().strip()
YOUTUBE_COOKIES_FILE = os.getenv("YOUTUBE_COOKIES_FILE", "").strip()
YT_PROXY       = os.getenv("YT_PROXY", "").strip()

DENO_REMOTE_COMPONENTS = ["ejs:github", "ejs:npm"]
DENO_REMOTE_COMPONENT = os.getenv("DENO_REMOTE_COMPONENT", "").strip() or random.choice(DENO_REMOTE_COMPONENTS)
DENO_FALLBACK_COMPONENT = os.getenv("DENO_FALLBACK_COMPONENT", "").strip() or (
    "ejs:npm" if DENO_REMOTE_COMPONENT == "ejs:github" else "ejs:github"
)

QUALITY_FORMATS = {
    "4K":    "bv*[height<=2160][ext=mp4]+ba[ext=m4a]/bv*[height<=2160]+ba/bv*[height<=1440]+ba/bv*[height<=1080]+ba/bv*[height<=720]+ba/b",
    "2160P": "bv*[height<=2160][ext=mp4]+ba[ext=m4a]/bv*[height<=2160]+ba/bv*[height<=1440]+ba/bv*[height<=1080]+ba/bv*[height<=720]+ba/b",
    "2K":    "bv*[height<=1440][ext=mp4]+ba[ext=m4a]/bv*[height<=1440]+ba/bv*[height<=1080]+ba/bv*[height<=720]+ba/b",
    "1440P": "bv*[height<=1440][ext=mp4]+ba[ext=m4a]/bv*[height<=1440]+ba/bv*[height<=1080]+ba/bv*[height<=720]+ba/b",
    "1080P": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/bv*[height<=720]+ba/b",
    "720P":  "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b",
}
YT_DLP_FORMAT = QUALITY_FORMATS.get(VIDEO_QUALITY, QUALITY_FORMATS["2K"])

def deno_ytdlp_args(remote_id):
    return f'--js-runtimes deno --remote-components {remote_id}'

def resolve_youtube_stream(url, cookies_file=""):
    """Returns (video_url, audio_url_or_empty)."""
    if not url or os.path.exists(url):
        return url, ""
    host = (urlparse(url).hostname or "").lower()
    if "youtu.be" not in host and "youtube.com" not in host:
        return url, ""

    remotes = [r for r in dict.fromkeys([DENO_REMOTE_COMPONENT, DENO_FALLBACK_COMPONENT]) if r]
    for remote in remotes:
        cmd = [
            "yt-dlp",
            "--js-runtimes", "deno",
            "--remote-components", remote,
            "--no-playlist",
            "--no-warnings",
            "--retries", "2",
            "--extractor-retries", "2",
            "-f", YT_DLP_FORMAT,
            "-g",
        ]
        if cookies_file and os.path.exists(cookies_file):
            cmd.extend(["--cookies", cookies_file])
        if YT_PROXY:
            cmd.extend(["--proxy", YT_PROXY])
        cmd.append(url)

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
            lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
            if res.returncode == 0 and lines:
                log(f"🔗 Resolved via yt-dlp ({remote})")
                v_url = lines[0]
                a_url = lines[1] if len(lines) > 1 else ""
                return v_url, a_url
            err = (res.stderr or "").strip().splitlines()
            log(f"⚠️ yt-dlp resolve failed ({remote}): {err[-1] if err else res.returncode}")
        except Exception as e:
            log(f"⚠️ yt-dlp resolve error ({remote}): {e}")
    return "", ""

TARGET_FPS = "30" if FPS_OPT == "1" else "60"

LOOP_INPUT = os.getenv("LOOP_COUNT", "0").strip().lower()
LOOP_ARG = ""
LOOP_MSG = "Once (No Loop)"
PLAYS = 1            # 0 = infinite
if LOOP_INPUT in ("24", "24h", "24h/24", "-1", "infinite", "inf"):
    LOOP_ARG = "-stream_loop -1 "
    LOOP_MSG = "Infinite (24 Hours)"
    PLAYS = 0
else:
    try:
        plays = int(LOOP_INPUT)
        if plays > 1:
            LOOP_ARG = f"-stream_loop {plays - 1} "
            LOOP_MSG = f"{plays} Times"
            PLAYS = plays
    except ValueError:
        pass

SAFETY_FACTOR = 0.8
MIN_BUFFER_SECS = 30
CACHE_FILE = os.path.join(tempfile.gettempdir(), "encoded_cache.ts")

def _tee():
    o = []
    if USE_YT:
        o.append(f"[f=flv:onfail=ignore:use_fifo=1]rtmp://a.rtmp.youtube.com/live2/{YOUTUBE_KEY}")
    if USE_FB:
        o.append(f"[f=flv:onfail=ignore:use_fifo=1]rtmps://live-api-s.facebook.com:443/rtmp/{FACEBOOK_KEY}")
    return "|".join(o)

# ═══════════════════════════════════════════════════════════
# FILTERS
# ═══════════════════════════════════════════════════════════
def crop_chain():
    return {
        "1": "scale=1080:1080:force_original_aspect_ratio=increase,crop=1080:1080,",
        "2": "scale=1080:1350:force_original_aspect_ratio=increase,crop=1080:1350,",
        "3": "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,",
        "4": "scale=1080:1440:force_original_aspect_ratio=increase,crop=1080:1440,",
        "5": "scale=1440:1080:force_original_aspect_ratio=increase,crop=1440:1080,",
    }.get(RATIO, "")

GAME_FILTERS = {
    "0": "",
    "1": "eq=brightness=0.02:contrast=1.18:saturation=1.25,hqdn3d=1.5:1.5:6:6,unsharp=3:3:0.75:3:3:0.0,",
    "2": "eq=brightness=0.02:contrast=1.20:saturation=1.22:gamma=1.11,vibrance=intensity=0.20,hqdn3d=1.5:1.5:6:6,cas=0.3,noise=alls=3:allf=t+u,unsharp=3:3:0.75:3:3:0.0,",
    "3": "eq=brightness=0.02:contrast=1.10:saturation=1.10:gamma=1.10,vibrance=intensity=0.10,hqdn3d=1.0:1.0:3:3,cas=0.15,noise=alls=2:allf=t+u,unsharp=3:3:0.2:3:3:0.0,",
    "4": "eq=brightness=0.15:contrast=1.20:gamma=1.25,unsharp=5:5:1.0:5:5:0.0,",
    "5": "eq=contrast=1.25:saturation=1.20,colorbalance=rs=0.08:gs=0.02:bs=-0.08,unsharp=5:5:1.2:5:5:0.0,",
    "6": "eq=contrast=1.35:saturation=1.55:gamma=1.05,unsharp=7:7:2.5:7:7:0.0,",
}

def build_vf(filter_id):
    game = GAME_FILTERS.get(filter_id, "")
    return f"{crop_chain()}{game}fps={TARGET_FPS}:round=near,scale=trunc(iw/2)*2:trunc(ih/2)*2"

def enc_flags(bitrate):
    b = f"{bitrate}M"
    buf = f"{bitrate * 2}M"
    return (
        f"-c:v libx264 -preset ultrafast -threads 0 -profile:v high -level:v 4.2 "
        f"-pix_fmt yuv420p -b:v {b} -maxrate {b} -bufsize {buf} "
        f"-r {TARGET_FPS} -fps_mode cfr "
        f"-g {TARGET_FPS} -keyint_min {TARGET_FPS} -sc_threshold 0 "
        f"-c:a aac -b:a 128k -ar 44100 -ac 2 "
        f"-max_muxing_queue_size 16384 "
    )

# ═══════════════════════════════════════════════════════════
# SMART TESTS
# ═══════════════════════════════════════════════════════════
def get_video_duration(url):
    log("⏱️ Probing source video duration...")
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.stdout.strip():
            dur = float(r.stdout.strip())
            log(f"   📏 Source Duration: {int(dur // 60)}m {int(dur % 60)}s ({int(dur)} seconds)")
            return dur
    except Exception:
        pass
    log("   ⚠️ Duration unknown.")
    return 0

def get_network_speeds():
    log("🌐 Checking Network Download & Upload Speed...")
    try:
        import speedtest
        st = speedtest.Speedtest()
        st.get_best_server()
        d = st.download() / 1_000_000
        u = st.upload() / 1_000_000
        log(f"   ⬇️ Download Speed: {d:.2f} Mbps")
        log(f"   ⬆️ Upload Speed: {u:.2f} Mbps")
        return d, u
    except Exception as e:
        log(f"   ⚠️ Speedtest error: {e}. Network check skipped.")
        return 0, 0

def measure_cpu_speed(url, vf_chain, flags, secs=12):
    is_local = os.path.exists(url)
    in_arg = f'-i "{url}"' if is_local else f'-thread_queue_size 8192 -i "{url}"'
    cmd = (f'ffmpeg -hide_banner -loglevel error -t {secs} {in_arg} '
           f'-filter_complex "[0:v]{vf_chain}[vid]" -map "[vid]" '
           f'{flags} -an -f null - -progress pipe:1 -nostats')
    speeds = []
    try:
        p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
        start = time.time()
        for line in p.stdout:
            if time.time() - start > secs + 20:
                p.kill()
                break
            m = re.match(r"speed=\s*([\d\.]+)x", line.strip())
            if m:
                speeds.append(float(m.group(1)))
        p.wait()
    except Exception:
        pass
    if not speeds:
        return 0.0
    tail = speeds[max(1, len(speeds) // 3):] or speeds
    return sum(tail) / len(tail)

# ═══════════════════════════════════════════════════════════
# BYTE BUFFER (Disk-backed)
# ═══════════════════════════════════════════════════════════
class ByteBuffer:
    SEG = 8 * 1024 * 1024

    def __init__(self, cap_bytes, directory):
        self.dir = directory
        os.makedirs(self.dir, exist_ok=True)
        self.segs = deque()
        self.pending = bytearray()
        self.size = 0
        self.cap = cap_bytes
        self.n = 0
        self.cv = threading.Condition()
        self.done = False

    def _flush_pending(self):
        path = os.path.join(self.dir, f"seg_{self.n:08d}.bin")
        self.n += 1
        with open(path, "wb") as f:
            f.write(self.pending)
        self.segs.append((path, len(self.pending)))
        self.pending = bytearray()

    def put(self, b):
        with self.cv:
            while self.size >= self.cap and not INTERRUPTED:
                self.cv.wait(1)
            self.pending.extend(b)
            self.size += len(b)
            if len(self.pending) >= self.SEG:
                self._flush_pending()
            self.cv.notify_all()

    def get(self, timeout=1):
        with self.cv:
            if not self.segs and not self.pending and not self.done:
                self.cv.wait(timeout)
            if self.segs:
                path, ln = self.segs.popleft()
                with open(path, "rb") as f:
                    data = f.read()
                try: os.remove(path)
                except Exception: pass
                self.size -= len(data)
                self.cv.notify_all()
                return data
            if self.pending:
                data = bytes(self.pending)
                self.pending = bytearray()
                self.size -= len(data)
                self.cv.notify_all()
                return data
            return None

    def finish(self):
        with self.cv:
            self.done = True
            self.cv.notify_all()

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)

# ═══════════════════════════════════════════════════════════
# STREAMING
# ═══════════════════════════════════════════════════════════
def stream_direct(url, game_name):
    n = int(USE_YT) + int(USE_FB)
    if n == 0:
        log("❌ No stream key configured for selected STREAM_MODE.")
        return False

    src_url, yt_audio_url = resolve_youtube_stream(url, YOUTUBE_COOKIES_FILE)
    if not src_url:
        log("❌ YouTube URL resolve nahi ho paya (429 / cookies / proxy check karo).")
        return False

    if os.path.exists(CACHE_FILE): os.remove(CACHE_FILE)

    src_dur = get_video_duration(src_url)

    _, upload = get_network_speeds()
    bitrate = BITRATE_REQ
    flags = enc_flags(bitrate)
    bytes_per_sec = bitrate * 1.1 * 1_000_000 / 8

    BUF_DIR = os.getenv("BUFFER_DIR", os.path.join(tempfile.gettempdir(), "stream_buf"))
    os.makedirs(BUF_DIR, exist_ok=True)
    ram_cap = int(shutil.disk_usage(BUF_DIR).free * 0.8)
    log(f"💾 Temp disk buffer: {BUF_DIR} | limit: {ram_cap / (1024**3):.2f} GB")
    log("🔍 Pre-Flight Test: Checking CPU...")

    chosen = FILTER
    speed = measure_cpu_speed(src_url, build_vf(chosen), flags)
    log(f"   🖥️ Filter {chosen} | CPU Speed: {speed:.2f}x")
    if speed <= 0: speed = 0.3
    chosen_speed = speed
    worst = speed * SAFETY_FACTOR

    if worst >= 1.0:
        chosen_buf = MIN_BUFFER_SECS
    elif src_dur > 0:
        chosen_buf = int(src_dur * (1.0 - worst)) + MIN_BUFFER_SECS
        max_possible_buf = int(src_dur - 15)
        if chosen_buf > max_possible_buf:
            chosen_buf = max_possible_buf
            log(f"   ✂️ Buffer capped at {chosen_buf}s (Source is only {int(src_dur)}s long).")
    else:
        chosen_buf = 300

    max_secs = int(ram_cap / bytes_per_sec)
    if chosen_buf > max_secs:
        log(f"   ⚠️ Poora buffer ({chosen_buf}s) disk me nahi aata. {max_secs}s tak limit.")
        chosen_buf = max_secs
    target_bytes = int(chosen_buf * bytes_per_sec)

    vf_chain = build_vf(chosen)
    log(f"✅ Your settings: Filter {chosen} | Bitrate {bitrate}M | CPU {chosen_speed:.2f}x")
    log(f"⚙️ Smart Buffer: {chosen_buf} sec ({chosen_buf / 60:.1f} min) = {target_bytes / (1024*1024):.0f} MB")

    is_local = os.path.exists(src_url)
    if is_local:
        inputs = f'-thread_queue_size 16384 -i "{src_url}" '
    else:
        inputs = (f'-rtbufsize 2G -thread_queue_size 16384 '
                  f'-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -i "{src_url}" ')

    filter_complex = ""
    audio_map = ""
    video_map = ""
    audio_file_exists = False
    yt_audio_idx = None

    if yt_audio_url and not AUDIO_URL:
        inputs += (f'-thread_queue_size 4096 -reconnect 1 -reconnect_streamed 1 '
                   f'-reconnect_delay_max 5 -i "{yt_audio_url}" ')
        yt_audio_idx = 1

    if AUDIO_URL:
        for remote_id in (DENO_REMOTE_COMPONENT, DENO_FALLBACK_COMPONENT):
            log(f"🎲 Deno audio fetch remote: {remote_id}")
            cookie_flag = f' --cookies "{YOUTUBE_COOKIES_FILE}"' if (YOUTUBE_COOKIES_FILE and os.path.exists(YOUTUBE_COOKIES_FILE)) else ""
            proxy_flag = f' --proxy "{YT_PROXY}"' if YT_PROXY else ""
            rc = subprocess.run(
                f'yt-dlp {deno_ytdlp_args(remote_id)}{cookie_flag}{proxy_flag} -f "{YT_DLP_FORMAT}" --extract-audio --audio-format mp3 "{AUDIO_URL}" -o "optional_audio.%(ext)s"',
                shell=True,
            ).returncode
            if rc == 0 and os.path.exists("optional_audio.mp3"):
                break
        if os.path.exists("optional_audio.mp3"):
            audio_file_exists = True
            inputs += '-thread_queue_size 4096 -stream_loop -1 -i "optional_audio.mp3" '
            filter_complex = f'[0:v]{vf_chain}[vid];[1:a]aresample=48000[a_out]'
            audio_map = '-map "[a_out]" '

    if os.path.exists("logo.png"):
        inputs += '-i "logo.png" '
        logo_idx = 2 if (audio_file_exists or yt_audio_idx is not None) else 1
        if audio_file_exists:
            filter_complex += f';[{logo_idx}:v]scale=160:-1[logo];[vid][logo]overlay=30:H-h-20[v_out]'
        else:
            filter_complex = f'[0:v]{vf_chain}[vid];[{logo_idx}:v]scale=160:-1[logo];[vid][logo]overlay=30:H-h-20[v_out]'
        log("🏷️ Watermark applied.")
        video_map = '-map "[v_out]" '
    else:
        if not audio_file_exists:
            filter_complex = f'[0:v]{vf_chain}[vid]'
        video_map = '-map "[vid]" '

    if not audio_file_exists:
        if yt_audio_idx is not None:
            audio_map = f'-map {yt_audio_idx}:a? -af "aresample=48000" '
        else:
            audio_map = '-map 0:a? -af "aresample=48000" '

    shortest = "-shortest " if audio_file_exists and PLAYS != 0 else ""

    if n == 1:
        target = (f"rtmp://a.rtmp.youtube.com/live2/{YOUTUBE_KEY}" if USE_YT
                  else f"rtmps://live-api-s.facebook.com:443/rtmp/{FACEBOOK_KEY}")
        out_format = f'-f flv "{target}"'
    else:
        out_format = f'-f tee "{_tee()}"'

    cmd1 = (f'ffmpeg -hide_banner -loglevel error -stats {inputs} '
            f'-filter_complex "{filter_complex}" {video_map}{audio_map} {shortest}'
            f'{flags} -flush_packets 1 -f mpegts pipe:1')

    cmd2 = (f'ffmpeg -hide_banner -loglevel info -stats -re -fflags +genpts -f mpegts -i pipe:0 '
            f'-map 0:v:0 -map 0:a? -c copy -flvflags no_duration_filesize {out_format}')

    p1 = subprocess.Popen(cmd1, shell=True, stdout=subprocess.PIPE)
    p2 = subprocess.Popen(cmd2, shell=True, stdin=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=False)

    def read_p2_logs():
        try:
            for line_bytes in iter(p2.stderr.readline, b''):
                safe = line_bytes.decode('utf-8', errors='ignore').strip()
                if "frame=" in safe or "speed=" in safe or "error" in safe.lower():
                    log(f"      [Sending] {safe[:150]}")
        except Exception: pass
    threading.Thread(target=read_p2_logs, daemon=True).start()

    buf = ByteBuffer(cap_bytes=target_bytes + 128 * 1024 * 1024, directory=BUF_DIR)

    # 🔥 SMART CACHE: Only open file if loop is needed
    cache_f = None
    if PLAYS == 0 or PLAYS > 1:
        cache_f = open(CACHE_FILE, "wb")
        log("💾 Loop detected. Saving to cache for 0% CPU loop.")
    else:
        log("⚡ Single play detected. NO cache saving (Saves Disk Space).")

    def reader():
        try:
            while not INTERRUPTED:
                c = p1.stdout.read(1024 * 1024)
                if not c: break
                buf.put(c)
                if cache_f: # 🔥 Only write if loop is needed
                    cache_f.write(c)
        except Exception: pass
        finally:
            buf.finish()
            if cache_f:
                cache_f.close()
    threading.Thread(target=reader, daemon=True).start()

    log(f"   $ Buffering Data (Target: {target_bytes / (1024*1024):.1f} MB)...")
    last_log = 0
    streamed_bytes = 0
    try:
        while buf.size < target_bytes and not buf.done and not INTERRUPTED:
            time.sleep(1)
            if time.time() - last_log >= 10:
                last_log = time.time()
                log(f"      📦 Buffering: {buf.size / target_bytes * 100:.1f}% complete...")

        if buf.size > 0 and not INTERRUPTED:
            log(f"\n✅ Buffer FULL ({buf.size / (1024*1024):.1f} MB)! Starting Stream...")
            last_status = time.time()
            starved = False
            while not INTERRUPTED:
                b = buf.get()
                if b is None:
                    if buf.done and buf.size == 0:
                        break
                    if not starved:
                        starved = True
                        log("   ⚠️ Buffer khali — CPU peeche hai, encoder ka wait...")
                    continue
                starved = False
                p2.stdin.write(b)
                p2.stdin.flush()
                streamed_bytes += len(b)
                if time.time() - last_status >= 30:
                    last_status = time.time()
                    log(f"   📊 Buffer left: {buf.size / bytes_per_sec:.0f}s ({buf.size / (1024*1024):.0f} MB)")

            log("✅ First Play finished.")
    except BrokenPipeError:
        log("❌ Stream pipe toot gayi (platform ne disconnect kiya).")
        return False
    except Exception as e:
        log(f"❌ Pipeline Error: {e}")
        return False
    finally:
        try: p2.stdin.close()
        except Exception: pass
        p1.terminate()
        try: p2.wait(timeout=15)
        except Exception: p2.terminate()
        buf.cleanup()
        if os.path.exists("optional_audio.mp3"): os.remove("optional_audio.mp3")

    if streamed_bytes == 0:
        log("❌ Koi stream data send nahi hua (input open/429 fail).")
        return False

    # ═══════════════════════════════════════════════════════════
    # PHASE 3: SMART LOOP FROM CACHE (0% CPU)
    # ═══════════════════════════════════════════════════════════
    if (PLAYS == 0 or PLAYS > 1) and os.path.exists(CACHE_FILE):
        log("\n🔄 PHASE 3: LOOPING FROM DISK CACHE (0% CPU LOAD)...")

        log("   ⏳ Waiting for cache file to finalize...")
        last_size = -1
        for _ in range(15):
            if INTERRUPTED: break
            curr_size = os.path.getsize(CACHE_FILE)
            if curr_size > 0 and curr_size == last_size:
                break
            last_size = curr_size
            time.sleep(1)

        loops_to_do = -1 if PLAYS == 0 else PLAYS - 1
        loop_arg = f"-stream_loop {loops_to_do} " if loops_to_do != -1 else "-stream_loop -1 "

        cmd_loop = (f'ffmpeg -hide_banner -loglevel info -stats {loop_arg}-re -i "{CACHE_FILE}" '
                    f'-map 0:v:0 -map 0:a? -c copy -flvflags no_duration_filesize {out_format}')

        p3 = subprocess.Popen(cmd_loop, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, universal_newlines=True)
        while p3.poll() is None:
            if INTERRUPTED: p3.terminate(); break
            line = p3.stderr.readline()
            if line and ("frame=" in line or "speed=" in line):
                log(f"   [Loop] {line.strip()[:120]}")
        p3.wait()

    if os.path.exists(CACHE_FILE): os.remove(CACHE_FILE)
    return True

def main():
    log("=" * 62)
    log("🎮 MASTER AGENT v37.6 — SMART CACHE (NO DISK FILL)")
    log(f"   Loop Setup : {LOOP_MSG}")
    log(f"   Ratio      : {RATIO} | Filter: {FILTER} | Bitrate: {BITRATE_REQ}M")
    log(f"   FPS Lock   : {TARGET_FPS} FPS")
    log(f"   Quality    : {VIDEO_QUALITY}")
    log(f"   Targets    : YT={'ON' if USE_YT else 'OFF'} | FB={'ON' if USE_FB else 'OFF'}")
    log(f"   Deno Remote: {DENO_REMOTE_COMPONENT} (fallback: {DENO_FALLBACK_COMPONENT})")
    log("=" * 62)

    if MANUAL_VIDEO_URL:
        log("🎯 Using MANUAL Video URL")
    else:
        log("❌ No Manual URL provided.")
        sys.exit(1)

    gap_seconds = STREAM_GAP_MIN * 60
    if gap_seconds > 0:
        log(f"⏳ Waiting for {STREAM_GAP_MIN} minutes before connecting...")
        for i in range(gap_seconds, 0, -10):
            if INTERRUPTED: return
            if i % 60 == 0:
                log(f"   ⏱️ Time remaining: {i // 60} minutes...")
            time.sleep(10)

    log("\n📡 Initializing Stream...")
    ok = stream_direct(MANUAL_VIDEO_URL, "Manual_Game")

    log("\n" + "=" * 62)
    log(f"{'✅ Complete' if ok else '❌ Failed'}")
    log("=" * 62)
    if not ok:
        sys.exit(1)

if __name__ == "__main__":
    main()
