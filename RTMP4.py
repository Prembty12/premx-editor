#!/usr/bin/env python3
"""
🎮 MASTER AGENT v39.4 — v39.2 FIXED (NO -g FETCH + PRE-FLIGHT + 720P MIN LOCK)
======================================================================
✅ v39.2 core (ByteBuffer, Smart Cache, Progressive Download) intact
✅ Direct URL fetch (-g) REMOVED — no 429/403, no 6-client spam
✅ v37.6 Pre-Flight restored: CPU Speed, Network Speed, Duration, Storage
✅ 720p MINIMUM LOCK: 360p reject, never downgrade below 720p
✅ Parallel stream from partial file as soon as 5 MB lands
"""
import os
import sys
import re
import time
import signal
import subprocess
import threading
import shutil
import tempfile
import json
import glob
from collections import deque
from datetime import datetime, timedelta, timezone

# ═══════════════════════════════════════════════════════════
# LOGGING & UTILS
# ═══════════════════════════════════════════════════════════
_SECRETS = []

def redact(msg):
    s = str(msg)
    for k in _SECRETS:
        if k and len(k) > 4:
            s = s.replace(k, "***REDACTED***")
    return s

def log(msg, end="\n"):
    sys.stderr.write(f"{redact(msg)}{end}")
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

_SECRETS = [k for k in (FACEBOOK_KEY, YOUTUBE_KEY) if k]

USE_YT = STREAM_MODE in ("yt", "both") and bool(YOUTUBE_KEY)
USE_FB = STREAM_MODE in ("fb", "both") and bool(FACEBOOK_KEY)

MANUAL_VIDEO_URL = os.getenv("MANUAL_VIDEO_URL", "").strip()
AUDIO_URL        = os.getenv("AUDIO_URL", "").strip()
YOUTUBE_COOKIES  = os.getenv("YOUTUBE_COOKIES", "").strip()

DOWNLOAD_QUALITY  = os.getenv("DOWNLOAD_QUALITY", "2").strip()
YT_OUTPUT_QUALITY = os.getenv("YT_OUTPUT_QUALITY", "3").strip()
FB_OUTPUT_QUALITY = os.getenv("FB_OUTPUT_QUALITY", "2").strip()

try:
    BITRATE_MANUAL = int(os.getenv("BITRATE", "12") or "12")
except ValueError:
    BITRATE_MANUAL = 12
if BITRATE_MANUAL <= 0:
    BITRATE_MANUAL = 12

RATIO          = os.getenv("RATIO", "3")
FILTER         = os.getenv("FILTER", "2")
SPEED_OPT      = os.getenv("SPEED", "1").strip()
FPS_OPT        = os.getenv("FPS", "1")
STREAM_GAP_MIN = int(os.getenv("STREAM_GAP_MIN", "2"))

TARGET_FPS = "30" if FPS_OPT == "1" else "60"

SPEED_MAP = {"1": 1.00, "2": 1.05, "3": 1.10, "4": 1.25, "5": 1.50, "6": 0.80}
SPEED_FACTOR = SPEED_MAP.get(SPEED_OPT, 1.00)

DOWNLOAD_HEIGHT = {"1": 720, "2": 1080, "3": 1440, "4": 2160, "5": 9999}
DOWNLOAD_LABEL  = {"1": "720p", "2": "1080p", "3": "2K", "4": "4K", "5": "Best"}

OUTPUT_QUALITY = {"1": 720, "2": 1080, "3": 1440, "4": 2160}
OUTPUT_LABEL   = {"1": "720p", "2": "1080p", "3": "2K", "4": "4K"}

YT_SHORT = OUTPUT_QUALITY.get(YT_OUTPUT_QUALITY, 1080)
FB_SHORT = OUTPUT_QUALITY.get(FB_OUTPUT_QUALITY, 1080)
YT_BITRATE = BITRATE_MANUAL
FB_BITRATE = BITRATE_MANUAL

LOOP_INPUT = os.getenv("LOOP_COUNT", "0").strip().lower()
LOOP_MSG = "Once (No Loop)"
PLAYS = 1
INFINITE = False
MAX_DURATION_SECS = None

if LOOP_INPUT in ("24", "24h", "24h/24", "-1", "infinite", "inf"):
    LOOP_MSG = "24 Hours" if LOOP_INPUT in ("24", "24h", "24h/24") else "Infinite"
    PLAYS = 0
    INFINITE = True
    if LOOP_INPUT in ("24", "24h", "24h/24"):
        MAX_DURATION_SECS = 24 * 60 * 60
else:
    try:
        plays = int(LOOP_INPUT)
        if plays > 1:
            LOOP_MSG = f"{plays} Times"
            PLAYS = plays
    except ValueError:
        pass

NEED_CACHE = (PLAYS == 0 or PLAYS > 1)

SAFETY_FACTOR = 0.8
MIN_BUFFER_SECS = 30
CACHE_FILE = os.path.join(tempfile.gettempdir(), "encoded_cache.ts")

# 🔥 720p MINIMUM LOCK
MIN_DOWNLOAD_HEIGHT = 720

# ═══════════════════════════════════════════════════════════
# URL PARSER
# ═══════════════════════════════════════════════════════════
def extract_video_id(url_or_id):
    u = url_or_id.strip()
    if re.match(r'^[A-Za-z0-9_-]{11}$', u):
        return u
    for pat in [
        r'[?&]v=([A-Za-z0-9_-]{11})',
        r'youtu\.be/([A-Za-z0-9_-]{11})',
        r'/(?:shorts|live|embed|v)/([A-Za-z0-9_-]{11})',
    ]:
        m = re.search(pat, u)
        if m: return m.group(1)
    return None

def is_direct_media(url):
    low = url.lower()
    return (low.endswith((".mp4", ".mkv", ".webm", ".mov", ".ts"))
            or ".m3u8" in low or ".mpd" in low)

# ═══════════════════════════════════════════════════════════
# YT-DLP ENV & VERIFY
# ═══════════════════════════════════════════════════════════
def ytdlp_env():
    env = os.environ.copy()
    deno_bin = os.path.expanduser("~/.deno/bin")
    if os.path.isdir(deno_bin) and deno_bin not in env.get("PATH", ""):
        env["PATH"] = deno_bin + ":" + env.get("PATH", "")
    return env

def verify_media_file(path):
    if not os.path.exists(path):
        return False, "File does not exist"
    size = os.path.getsize(path)
    if size < 1024:
        return False, f"File too small ({size} bytes)"
    cmd = ["ffprobe", "-v", "error", "-show_entries",
           "format=duration,size:stream=codec_type,codec_name,width,height",
           "-of", "json", path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return False, f"ffprobe failed: {r.stderr[:200]}"
        info = json.loads(r.stdout)
        dur = float(info.get("format", {}).get("duration", 0) or 0)
        streams = info.get("streams", [])
        has_video = any(s.get("codec_type") == "video" for s in streams)
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
        w = int(vstream.get("width", 0)) if vstream and vstream.get("width") else 0
        h = int(vstream.get("height", 0)) if vstream and vstream.get("height") else 0
        if dur <= 0:
            return False, "Duration is 0 (corrupt file)"
        if not has_video:
            return False, "No video stream in file"
        return True, f"OK: {dur:.1f}s, {w}x{h}, video=yes, audio={'yes' if has_audio else 'no'}"
    except Exception as e:
        return False, f"Verify error: {e}"

# ═══════════════════════════════════════════════════════════
# FILTERS & ENCODING
# ═══════════════════════════════════════════════════════════
def crop_chain_for(ratio_id, short_side):
    aspect = {"1":(1,1), "2":(4,5), "3":(9,16), "4":(3,4), "5":(4,3)}.get(ratio_id, (9,16))
    ar_w, ar_h = aspect
    if ar_w <= ar_h:
        out_w = short_side
        out_h = int(round(short_side * ar_h / ar_w))
    else:
        out_h = short_side
        out_w = int(round(short_side * ar_w / ar_h))
    out_w -= out_w % 2
    out_h -= out_h % 2
    return (f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},")

GAME_FILTERS = {
    "0": "",
    "1": "eq=brightness=0.02:contrast=1.18:saturation=1.25,hqdn3d=1.5:1.5:6:6,unsharp=3:3:0.75:3:3:0.0,",
    "2": "eq=brightness=0.02:contrast=1.20:saturation=1.22:gamma=1.11,vibrance=intensity=0.20,hqdn3d=1.5:1.5:6:6,cas=0.3,noise=alls=3:allf=t+u,unsharp=3:3:0.75:3:3:0.0,",
    "3": "eq=brightness=0.02:contrast=1.10:saturation=1.10:gamma=1.10,vibrance=intensity=0.10,hqdn3d=1.0:1.0:3:3,cas=0.15,noise=alls=2:allf=t+u,unsharp=3:3:0.2:3:3:0.0,",
    "4": "eq=brightness=0.15:contrast=1.20:gamma=1.25,unsharp=5:5:1.0:5:5:0.0,",
    "5": "eq=contrast=1.25:saturation=1.20,colorbalance=rs=0.08:gs=0.02:bs=-0.08,unsharp=5:5:1.2:5:5:0.0,",
    "6": "eq=contrast=1.35:saturation=1.55:gamma=1.05,unsharp=7:7:2.5:7:7:0.0,",
}

def build_vf(filter_id, short_side):
    game = GAME_FILTERS.get(filter_id, "")
    crop = crop_chain_for(RATIO, short_side)
    sp = f"setpts=PTS/{SPEED_FACTOR}," if SPEED_FACTOR != 1.0 else ""
    return f"{crop}{game}{sp}fps={TARGET_FPS}:round=near,scale=trunc(iw/2)*2:trunc(ih/2)*2"

def audio_chain():
    return f"aresample=48000,atempo={SPEED_FACTOR}" if SPEED_FACTOR != 1.0 else "aresample=48000"

def enc_flags(bitrate_mbps):
    b = f"{bitrate_mbps}M"
    buf = f"{bitrate_mbps * 2}M"
    return (
        f"-c:v libx264 -preset ultrafast -threads 0 -profile:v high -level:v 4.2 "
        f"-pix_fmt yuv420p -b:v {b} -maxrate {b} -bufsize {buf} "
        f"-r {TARGET_FPS} -fps_mode cfr "
        f"-g {TARGET_FPS} -keyint_min {TARGET_FPS} -sc_threshold 0 "
        f"-c:a aac -b:a 128k -ar 44100 -ac 2 "
        f"-max_muxing_queue_size 16384 "
    )

# ═══════════════════════════════════════════════════════════
# PRE-FLIGHT TESTS (v37.6 RESTORED)
# ═══════════════════════════════════════════════════════════
def get_video_duration(source):
    log("⏱️ Probing source duration...")
    cmd = ["ffprobe","-v","error","-show_entries","format=duration",
           "-of","default=noprint_wrappers=1:nokey=1", source]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.stdout.strip():
            dur = float(r.stdout.strip())
            log(f"   📏 Duration: {int(dur//60)}m {int(dur%60)}s ({int(dur)} seconds)")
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

def measure_cpu_speed(source, vf_chain, flags, secs=12):
    is_local = os.path.exists(source)
    conn = "" if is_local else "-reconnect 1 -reconnect_streamed
