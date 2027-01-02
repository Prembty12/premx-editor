#!/usr/bin/env python3
"""
🎮 MASTER AGENT v39.2 — BACKGROUND DOWNLOAD + INSTANT STREAM + SMART BUFFER
======================================================================
✅ Direct URL: 0 sec wait instant stream
✅ YouTube URL: Background 2K/1080p download + stream from partial file
✅ itag + resolution inspector (shows actual 2K/1080p/720p/360p)
✅ v37.6 Smart Buffer (CPU slow -> bada buffer -> 1x smooth)
✅ v37.6 Smart Cache (Loop=1 no cache | Loop>1 0% CPU loop)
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

# ── YouTube itag to resolution mapping ──
ITAG_MAP = {
    "18":  (640, 360,  "360p"),
    "22":  (1280, 720, "720p"),
    "37":  (1920, 1080,"1080p"),
    "137": (1920, 1080,"1080p"),
    "248": (1920, 1080,"1080p WebM"),
    "299": (1920, 1080,"1080p60"),
    "271": (2560, 1440,"2K (1440p)"),
    "313": (3840, 2160,"4K (2160p)"),
    "140": (0, 0,      "Audio 128k"),
    "251": (0, 0,      "Audio 160k WebM"),
}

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
# YT-DLP ENV + RESOLUTION INSPECTOR
# ═══════════════════════════════════════════════════════════
def ytdlp_env():
    env = os.environ.copy()
    deno_bin = os.path.expanduser("~/.deno/bin")
    if os.path.isdir(deno_bin) and deno_bin not in env.get("PATH", ""):
        env["PATH"] = deno_bin + ":" + env.get("PATH", "")
    return env

def get_deno_path():
    env = ytdlp_env()
    return shutil.which("deno", path=env.get("PATH")) or os.path.expanduser("~/.deno/bin/deno")

def inspect_stream_resolution(url, requested_label, requested_h, client):
    """Inspect actual resolution via ffprobe or itag fallback."""
    log("🔍 Inspecting ACTUAL stream resolution...")
    m_itag = re.search(r'[?&]itag=(\d+)', url)
    itag = m_itag.group(1) if m_itag else None

    # Try ffprobe first
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-headers", "User-Agent: Mozilla/5.0\r\n",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,codec_name,r_frame_rate",
            "-of", "csv=p=0",
            url,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            parts = r.stdout.strip().split(",")
            w = int(parts[0]) if parts[0].isdigit() else 0
            h = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            codec = parts[2] if len(parts) > 2 else "?"
            fps_s = parts[3] if len(parts) > 3 else "?"

            if h >= 2160: res_name = "4K"
            elif h >= 1440: res_name = "2K"
            elif h >= 1080: res_name = "1080p"
            elif h >= 720: res_name = "720p"
            elif h >= 480: res_name = "480p"
            else: res_name = f"{h}p"

            log(f"   📺 ACTUAL STREAM: {w}x{h} ({res_name}) | Codec: {codec} | FPS: {fps_s}")
            log(f"   🔧 Source client: {client} | itag={itag or '?'}")

            if h >= requested_h or requested_h >= 9999:
                log(f"   ✅ QUALITY MATCH: Requested {requested_label} → Got {res_name}")
            else:
                log(f"   ⚠️ QUALITY MISMATCH: Requested {requested_label} → Got {res_name}")
            return w, h, res_name
    except Exception:
        pass

    # Fallback: itag mapping
    if itag and itag in ITAG_MAP:
        w, h, res_name = ITAG_MAP[itag]
        log(f"   📺 ACTUAL STREAM (via itag): {w}x{h} ({res_name}) | itag={itag}")
        log(f"   🔧 Source client: {client}")
        if h >= requested_h or requested_h >= 9999:
            log(f"   ✅ QUALITY MATCH: Requested {requested_label} → Got {res_name}")
        else:
            log(f"   ⚠️ QUALITY MISMATCH: Requested {requested_label} → Got {res_name}")
        return w, h, res_name

    log(f"   ⚠️ Could not determine resolution (itag={itag})")
    return 0, 0, "unknown"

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
# PRE-FLIGHT TESTS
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
    cmd = (f'ffmpeg -hide_banner -loglevel error -t {secs} -thread_queue_size 8192 '
           f'-i "{source}" -filter_complex "[0:v]{vf_chain}[vid]" -map "[vid]" '
           f'{flags} -an -f null - -progress pipe:1 -nostats')
    speeds = []
    try:
        p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
        start = time.time()
        for line in p.stdout:
            if time.time() - start > secs + 20:
                p.kill(); p.wait(timeout=5); break
            m = re.match(r"speed=\s*([\d\.]+)x", line.strip())
            if m: speeds.append(float(m.group(1)))
        p.wait()
    except Exception:
        pass
    if not speeds: return 0.0
    tail = speeds[max(1, len(speeds)//3):] or speeds
    return sum(tail) / len(tail)

# ═══════════════════════════════════════════════════════════
# BYTE BUFFER (v37.6 intact)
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

    def size_snapshot(self):
        with self.cv:
            return self.size

    def finish(self):
        with self.cv:
            self.done = True
            self.cv.notify_all()

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)

# ═══════════════════════════════════════════════════════════
# STREAMING ENGINE
# ═══════════════════════════════════════════════════════════
def build_inputs_and_graph(source, short_side):
    vf_chain = build_vf(FILTER, short_side)
    filter_complex = ""
    has_audio_file = False
    next_input_idx = 1

    if isinstance(source, list):
        log("   ⚡ Multi-stream mode: on-the-fly video+audio merge (NO download)")
        video_url = source[0]
        audio_stream_url = source[1] if len(source) > 1 else None

        input_opts = (f'-rtbufsize 2G -thread_queue_size 16384 '
                      f'-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 '
                      f'-i "{video_url}" ')

        if audio_stream_url:
            input_opts += (f'-thread_queue_size 8192 '
                           f'-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 '
                           f'-i "{audio_stream_url}" ')
            filter_complex = f'[0:v]{vf_chain}[vid];[1:a]{audio_chain()}[a_out]'
            audio_map = '-map "[a_out]" '
            next_input_idx = 2
        else:
            filter_complex = f'[0:v]{vf_chain}[vid]'
            audio_map = '-map 0:a? -af "' + audio_chain() + '" '
            next_input_idx = 1
        video_map = '-map "[vid]" '
    else:
        if os.path.exists(source):
            log(f"   📁 Local file mode: {source}")
            input_opts = f'-thread_queue_size 16384 -i "{source}" '
        else:
            log(f"   🌐 Remote URL mode: {source[:80]}...")
            input_opts = (f'-rtbufsize 2G -thread_queue_size 16384 '
                          f'-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 '
                          f'-i "{source}" ')
        filter_complex = f'[0:v]{vf_chain}[vid]'
        video_map = '-map "[vid]" '
        audio_map = '-map 0:a? -af "' + audio_chain() + '" '
        next_input_idx = 1

    if AUDIO_URL:
        subprocess.run(
            f'yt-dlp --extract-audio --audio-format mp3 "{AUDIO_URL}" '
            f'-o "optional_audio.%(ext)s" --no-playlist --no-progress',
            shell=True, capture_output=True, env=ytdlp_env()
        )
        if os.path.exists("optional_audio.mp3"):
            has_audio_file = True
            loop_a = "-stream_loop -1 " if INFINITE else ""
            input_opts += f'-thread_queue_size 4096 {loop_a}-i "optional_audio.mp3" '
            filter_complex += f';[{next_input_idx}:a]{audio_chain()}[a_out_ext]'
            audio_map = '-map "[a_out_ext]" '
            next_input_idx += 1

    if os.path.exists("logo.png"):
        input_opts += '-i "logo.png" '
        filter_complex += (f';[{next_input_idx}:v]scale=160:-1[logo]'
                          f';[vid][logo]overlay=30:H-h-20[v_out]')
        video_map = '-map "[v_out]" '
        log("🏷️ Watermark applied.")

    shortest = "-shortest " if (has_audio_file and PLAYS != 0) else ""
    return input_opts, filter_complex, video_map, audio_map, shortest

def stream_to_targets(source, targets, short_side, bitrate_mbps, label):
    if not targets:
        return False

    if isinstance(source, list):
        probe_src = source[0]
        log(f"   ⚡ [{label}] Multi-stream source ({len(source)} URLs)")
    else:
        probe_src = source
        if not os.path.exists(source) and not source.startswith(("http://", "https://")):
            log(f"   ❌ [{label}] Source missing: {source}")
            return False

    if os.path.exists(CACHE_FILE):
        try: os.remove(CACHE_FILE)
        except Exception: pass

    flags = enc_flags(bitrate_mbps)
    bytes_per_sec = bitrate_mbps * 1.1 * 1_000_000 / 8

    BUF_DIR = os.getenv("BUFFER_DIR", os.path.join(tempfile.gettempdir(), f"stream_buf_{label}"))
    os.makedirs(BUF_DIR, exist_ok=True)
    ram_cap = int(shutil.disk_usage(BUF_DIR).free * 0.8)
    log(f"💾 Temp disk buffer: {BUF_DIR} | limit: {ram_cap / (1024**3):.2f} GB")

    get_network_speeds()

    inputs, filter_complex, video_map, audio_map, shortest = \
        build_inputs_and_graph(source, short_side)

    if len(targets) == 1:
        out_format = f'-f flv "{targets[0]}"'
    else:
        tee = "|".join(f"[f=flv]{t}" for t in targets)
        out_format = f'-f tee "{tee}"'

    src_dur = get_video_duration(probe_src)
    log("🔍 Pre-Flight Test: Checking CPU...")
    speed = measure_cpu_speed(probe_src, build_vf(FILTER, short_side), flags)
    log(f"   🖥️ [{label}] CPU: {speed:.2f}x | Bitrate: {bitrate_mbps}M | Short side: {short_side}px")
    if speed <= 0: speed = 0.3
    chosen_speed = speed
    worst = speed * SAFETY_FACTOR

    if worst >= 1.0:
        chosen_buf = MIN_BUFFER_SECS
        log(f"   ✅ CPU fast ({speed:.2f}x >= 1.0x) → min buffer {MIN_BUFFER_SECS}s")
    elif src_dur > 0:
        chosen_buf = int(src_dur * (1.0 - worst)) + MIN_BUFFER_SECS
        max_possible_buf = int(src_dur - 15)
        if chosen_buf > max_possible_buf:
            chosen_buf = max_possible_buf
            log(f"   ✂️ Buffer capped at {chosen_buf}s (Source is only {int(src_dur)}s long).")
        log(f"   ⚡ CPU slow ({speed:.2f}x) → large buffer {chosen_buf}s (1x smooth)")
    else:
        chosen_buf = 300
        log("   ⚙️ Unknown duration → 300s buffer")

    max_secs = int(ram_cap / bytes_per_sec)
    if chosen_buf > max_secs:
        log(f"   ⚠️ [{label}] Buffer capped to {max_secs}s (disk limit).")
        chosen_buf = max_secs
    target_bytes = int(chosen_buf * bytes_per_sec)
    log(f"   ⚙️ [{label}] Smart buffer: {chosen_buf}s ({chosen_buf/60:.1f} min) "
        f"= {target_bytes/(1024*1024):.0f} MB")

    log(f"   📹 [{label}] Target output: {short_side}px short @ {bitrate_mbps}M | FPS: {TARGET_FPS}")

    cmd1 = (f'ffmpeg -hide_banner -loglevel error -stats {inputs} '
            f'-filter_complex "{filter_complex}" {video_map}{audio_map} {shortest}'
            f'{flags} -flush_packets 1 -f mpegts pipe:1')
    cmd2 = (f'ffmpeg -hide_banner -loglevel info -stats -re -f mpegts -i pipe:0 '
            f'-c copy -flvflags no_duration_filesize -flush_packets 1 {out_format}')

    log(f"   🎬 [{label}] Starting encoder...")
    p1 = subprocess.Popen(cmd1, shell=True, stdout=subprocess.PIPE)
    p2 = subprocess.Popen(cmd2, shell=True, stdin=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=False)

    def read_p1_errors():
        try:
            for line_bytes in iter(p1.stderr.readline, b''):
                safe = line_bytes.decode('utf-8', errors='ignore').strip()
                if safe:
                    log(f"      [enc-{label}] {safe[:180]}")
        except Exception:
            pass
    threading.Thread(target=read_p1_errors, daemon=True).start()

    def read_p2_logs():
        try:
            for line_bytes in iter(p2.stderr.readline, b''):
                safe = line_bytes.decode('utf-8', errors='ignore').strip()
                if ("frame=" in safe or "speed=" in safe
                        or "error" in safe.lower()):
                    log(f"      [rtmp-{label}] {safe[:150]}")
        except Exception:
            pass
    threading.Thread(target=read_p2_logs, daemon=True).start()

    buf = ByteBuffer(cap_bytes=target_bytes + 128 * 1024 * 1024, directory=BUF_DIR)

    cache_f = None
    if NEED_CACHE:
        cache_f = open(CACHE_FILE, "wb")
        log(f"   💾 [{label}] Cache enabled (looping mode — 0% CPU loop)")
    else:
        log(f"   ⚡ [{label}] Single play — NO cache (saves disk space)")

    def reader():
        try:
            while not INTERRUPTED:
                c = p1.stdout.read(1024 * 1024)
                if not c: break
                buf.put(c)
                if cache_f: cache_f.write(c)
        except Exception:
            pass
        finally:
            buf.finish()
            if cache_f:
                try: cache_f.close()
                except Exception: pass

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()

    log(f"   📦 [{label}] Buffering Data (Target: {target_bytes / (1024*1024):.1f} MB)...")
    last_log = 0
    ok = False
    try:
        while (buf.size_snapshot() < target_bytes and not buf.done
               and not INTERRUPTED):
            time.sleep(1)
            if time.time() - last_log >= 10:
                last_log = time.time()
                sz = buf.size_snapshot()
                if target_bytes > 0:
                    log(f"      📦 [{label}] {sz / target_bytes * 100:.1f}% buffered...")

        if buf.size_snapshot() > 0 and not INTERRUPTED:
            log(f"\n✅ [{label}] Buffer FULL ({buf.size_snapshot() / (1024*1024):.1f} MB)! Starting Stream...")
            log(f"   🚀 SENDING TO: {targets[0][:60]}...")
            last_status = time.time()
            starved = False
            while not INTERRUPTED:
                b = buf.get()
                if b is None:
                    if buf.done and buf.size_snapshot() == 0:
                        break
                    if not starved:
                        starved = True
                        log(f"   ⚠️ [{label}] Buffer khali — CPU peeche hai, encoder wait...")
                    continue
                starved = False
                try:
                    p2.stdin.write(b); p2.stdin.flush()
                except BrokenPipeError:
                    log(f"   ❌ [{label}] Pipe closed by platform.")
                    break
                if time.time() - last_status >= 30:
                    last_status = time.time()
                    sz = buf.size_snapshot()
                    log(f"   📊 [{label}] Buffer left: {sz / bytes_per_sec:.0f}s "
                        f"({sz / (1024*1024):.0f} MB)")
            log(f"✅ [{label}] First play finished.")
            ok = True
    except Exception as e:
        log(f"❌ [{label}] Pipeline error: {e}")
    finally:
        try: p2.stdin.close()
        except Exception: pass
        p1.terminate()
        try: p1.wait(timeout=10)
        except Exception:
            try: p1.kill()
            except Exception: pass
        try: p2.wait(timeout=15)
        except Exception:
            try: p2.terminate()
            except Exception: pass
        reader_thread.join(timeout=15)
        buf.cleanup()
        if os.path.exists("optional_audio.mp3"):
            try: os.remove("optional_audio.mp3")
            except Exception: pass

    if (NEED_CACHE and os.path.exists(CACHE_FILE)
            and os.path.getsize(CACHE_FILE) > 0):
        log(f"\n🔄 [{label}] PHASE 3: LOOPING FROM DISK CACHE (0% CPU)...")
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
        loop_arg = "-stream_loop -1 " if loops_to_do == -1 else f"-stream_loop {loops_to_do} "

        if len(targets) == 1:
            out_fmt_loop = f'-f flv "{targets[0]}"'
        else:
            tee = "|".join(f"[f=flv]{t}" for t in targets)
            out_fmt_loop = f'-f tee "{tee}"'

        cmd_loop = (f'ffmpeg -hide_banner -loglevel info -stats {loop_arg}'
                    f'-re -i "{CACHE_FILE}" -c copy -flvflags no_duration_filesize '
                    f'-flush_packets 1 {out_fmt_loop}')

        p3 = subprocess.Popen(cmd_loop, shell=True, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, universal_newlines=True)
        deadline = time.time() + MAX_DURATION_SECS if MAX_DURATION_SECS else None
        while p3.poll() is None:
            if INTERRUPTED:
                p3.terminate(); break
            if deadline and time.time() >= deadline:
                log(f"   ⏰ [{label}] 24h deadline reached — stopping loop.")
                p3.terminate(); break
            line = p3.stderr.readline()
            if line and ("frame=" in line or "speed=" in line):
                log(f"   [Loop-{label}] {line.strip()[:120]}")
        try: p3.wait(timeout=15)
        except Exception:
            try: p3.terminate()
            except Exception: pass

    if os.path.exists(CACHE_FILE):
        try: os.remove(CACHE_FILE)
        except Exception: pass
    return ok

# ═══════════════════════════════════════════════════════════
# PROGRESSIVE DOWNLOAD + INSTANT STREAM
# ═══════════════════════════════════════════════════════════
def progressive_download_stream(url, quality_id, targets, short_side, bitrate_mbps, label):
    """
    Download in background, stream from partial file as data arrives.
    """
    max_h = DOWNLOAD_HEIGHT.get(quality_id, 1080)
    video_id = extract_video_id(url)
    watch_url = f"https://www.youtube.com/watch?v={video_id}" if video_id else url
    fmt = f"bv*[height<={max_h}]+ba/b[height<={max_h}]/bv*+ba/b"

    env = ytdlp_env()
    deno_path = get_deno_path()

    out_file = "source_video.mp4"
    for old in (out_file, "source_video.mkv", "source_video.webm"):
        if os.path.exists(old):
            try: os.remove(old)
            except Exception: pass

    cmd_dl = [
        "yt-dlp",
        "--js-runtimes", f"deno:{deno_path}",
        "--remote-components", "ejs:github",
        "--no-playlist",
        "--no-part",
        "--merge-output-format", "mp4",
        "--extractor-args", "youtube:player_client=web,web_safari,tv",
        "-f", fmt,
        "-o", out_file,
    ]
    if YOUTUBE_COOKIES:
        with open("cookies.txt", "w") as f:
            f.write(YOUTUBE_COOKIES)
        cmd_dl += ["--cookies", "cookies.txt"]
    cmd_dl.append(watch_url)

    log(f"⬇️ Starting background download ({DOWNLOAD_LABEL.get(quality_id,'1080p')})...")
    dl_proc = subprocess.Popen(cmd_dl, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT,
                               universal_newlines=True, env=env)

    def monitor_dl():
        try:
            for line in dl_proc.stdout:
                line = line.strip()
                if line and ("download" in line.lower() or "merg" in line.lower()
                             or "error" in line.lower() or "100%" in line):
                    log(f"   [dl] {line[:180]}")
        except Exception:
            pass
    threading.Thread(target=monitor_dl, daemon=True).start()

    log("⏳ Waiting for download to start...")
    wait_start = time.time()
    while time.time() - wait_start < 60:
        if os.path.exists(out_file) and os.path.getsize(out_file) > 5 * 1024 * 1024:
            log(f"   ✅ Download started: {os.path.getsize(out_file)/(1024*1024):.1f} MB")
            break
        if dl_proc.poll() is not None:
            log(f"   ❌ Download failed (exit {dl_proc.returncode})")
            return False
        time.sleep(1)

    if not os.path.exists(out_file):
        log("   ❌ Download file not created")
        return False

    log(f"🚀 Starting stream from partial file...")
    vf_chain = build_vf(FILTER, short_side)
    inputs = f'-thread_queue_size 16384 -i "{out_file}" '
    filter_complex = f'[0:v]{vf_chain}[vid]'
    video_map = '-map "[vid]" '
    audio_map = '-map 0:a? -af "aresample=48000" '
    flags = enc_flags(bitrate_mbps)

    if len(targets) == 1:
        out_format = f'-f flv "{targets[0]}"'
    else:
        tee = "|".join(f"[f=flv]{t}" for t in targets)
        out_format = f'-f tee "{tee}"'

    cmd1 = (f'ffmpeg -hide_banner -loglevel error -stats {inputs} '
            f'-filter_complex "{filter_complex}" {video_map}{audio_map} '
            f'{flags} -flush_packets 1 -f mpegts pipe:1')
    cmd2 = (f'ffmpeg -hide_banner -loglevel info -stats -re -f mpegts -i pipe:0 '
            f'-c copy -flvflags no_duration_filesize -flush_packets 1 {out_format}')

    p1 = subprocess.Popen(cmd1, shell=True, stdout=subprocess.PIPE)
    p2 = subprocess.Popen(cmd2, shell=True, stdin=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=False)

    last_log = 0
    try:
        while not INTERRUPTED:
            chunk = p1.stdout.read(1024 * 1024)
            if not chunk:
                break
            try:
                p2.stdin.write(chunk); p2.stdin.flush()
            except BrokenPipeError:
                log("   ❌ Pipe closed by platform")
                break
            if time.time() - last_log >= 30:
                last_log = time.time()
                if os.path.exists(out_file):
                    sz = os.path.getsize(out_file) / (1024 * 1024)
                    dl_done = dl_proc.poll() is not None
                    log(f"   📊 [{label}] Download: {sz:.1f} MB | {'DONE' if dl_done else 'running'}")
    except Exception as e:
        log(f"❌ [{label}] Pipeline error: {e}")
    finally:
        try: p2.stdin.close()
        except Exception: pass
        p1.terminate()
        try: p2.wait(timeout=15)
        except Exception: p2.terminate()
        if dl_proc.poll() is None:
            log("   ⏸️ Stopping background download...")
            dl_proc.terminate()
            try: dl_proc.wait(timeout=10)
            except Exception: dl_proc.kill()

    return True

# ═══════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════
def main():
    log("=" * 62)
    log("🎮 MASTER AGENT v39.2 — BACKGROUND DOWNLOAD + INSTANT STREAM")
    log(f"   Loop Setup   : {LOOP_MSG}")
    log(f"   Fetch Quality: {DOWNLOAD_LABEL.get(DOWNLOAD_QUALITY,'1080p')}")
    log(f"   YT Output    : {OUTPUT_LABEL.get(YT_OUTPUT_QUALITY,'1080p')} @ {YT_BITRATE}M")
    log(f"   FB Output    : {OUTPUT_LABEL.get(FB_OUTPUT_QUALITY,'1080p')} @ {FB_BITRATE}M")
    log(f"   Ratio        : {RATIO} | Filter: {FILTER} | FPS: {TARGET_FPS}")
    log(f"   Speed        : {SPEED_FACTOR}x")
    log("=" * 62)

    if not MANUAL_VIDEO_URL:
        log("❌ No video URL provided.")
        return

    gap_seconds = STREAM_GAP_MIN * 60
    if gap_seconds > 0:
        log(f"⏳ Waiting {STREAM_GAP_MIN} min before connecting...")
        for i in range(gap_seconds, 0, -10):
            if INTERRUPTED: return
            if i % 60 == 0:
                log(f"   ⏱️ {i // 60} min remaining...")
            time.sleep(10)

    yt_url = f"rtmp://a.rtmp.youtube.com/live2/{YOUTUBE_KEY}" if USE_YT else None
    fb_url = f"rtmps://live-api-s.facebook.com:443/rtmp/{FACEBOOK_KEY}" if USE_FB else None

    if not USE_YT and not USE_FB:
        log("❌ No platform enabled. Check STREAM_MODE and keys.")
        return

    same_quality = (YT_SHORT == FB_SHORT and YT_BITRATE == FB_BITRATE)
    both_active = USE_YT and USE_FB

    def get_targets_and_spec():
        if not both_active or same_quality:
            targets = []
            if USE_YT: targets.append(yt_url)
            if USE_FB: targets.append(fb_url)
            short = YT_SHORT if USE_YT else FB_SHORT
            bitrate = YT_BITRATE if USE_YT else FB_BITRATE
            lbl = "YT+FB" if len(targets) == 2 else ("YT" if USE_YT else "FB")
            return [(targets, short, bitrate, lbl)]
        else:
            return [
                ([yt_url], YT_SHORT, YT_BITRATE, "YT"),
                ([fb_url], FB_SHORT, FB_BITRATE, "FB"),
            ]

    if is_direct_media(MANUAL_VIDEO_URL):
        log("🎯 Direct media URL — streaming as-is (0 sec wait)")
        for targets, short, bitrate, lbl in get_targets_and_spec():
            stream_to_targets(MANUAL_VIDEO_URL, targets, short, bitrate, lbl)
    else:
        log("\n⚡ Trying direct URL fetch (NO DOWNLOAD)...")
        max_h = DOWNLOAD_HEIGHT.get(DOWNLOAD_QUALITY, 1080)
        label = DOWNLOAD_LABEL.get(DOWNLOAD_QUALITY, "1080p")
        video_id = extract_video_id(MANUAL_VIDEO_URL)
        watch_url = f"https://www.youtube.com/watch?v={video_id}" if video_id else MANUAL_VIDEO_URL
        fmt = f"bv*[height<={max_h}]+ba/b[height<={max_h}]/bv*+ba/b"
        deno_path = get_deno_path()

        urls = None
        for client in ["android_vr", "ios", "android", "tv", "web_safari", "mweb"]:
            log(f"   🎭 Trying player_client={client}...")
            cmd = [
                "yt-dlp", "--js-runtimes", f"deno:{deno_path}",
                "--remote-components", "ejs:github", "--no-playlist",
                "--no-warnings", "--extractor-args", f"youtube:player_client={client}",
                "-f", fmt, "-g",
            ]
            if YOUTUBE_COOKIES:
                with open("cookies.txt", "w") as f:
                    f.write(YOUTUBE_COOKIES)
                cmd += ["--cookies", "cookies.txt"]
            cmd.append(watch_url)
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, env=ytdlp_env())
                if r.returncode == 0 and r.stdout.strip():
                    urls = [l.strip() for l in r.stdout.strip().split("\n") if l.strip()]
                    log(f"   ✅ [{client}] Got {len(urls)} URL(s)")
                    w, h, res_name = inspect_stream_resolution(urls[0], label, max_h, client)
                    if h > 0 and h < max_h * 0.8:
                        log(f"   ⚠️ REJECTED: {res_name} too low for {label}")
                        urls = None
                        continue
                    break
                else:
                    err = (r.stderr or "").strip().split("\n")[-1] if r.stderr else "unknown"
                    log(f"      [{client}] failed: {err[:140]}")
            except Exception as e:
                log(f"      [{client}] error: {e}")

        if urls:
            source = urls[0] if len(urls) == 1 else urls
            log("   ✅ Using direct URL (NO download)")
            for targets, short, bitrate, lbl in get_targets_and_spec():
                stream_to_targets(source, targets, short, bitrate, lbl)
        else:
            log("\n🔄 Direct fetch failed or too low quality.")
            log("   📥 Using Background Download + Instant Stream (2K/1080p)")
            for targets, short, bitrate, lbl in get_targets_and_spec():
                progressive_download_stream(MANUAL_VIDEO_URL, DOWNLOAD_QUALITY,
                                            targets, short, bitrate, lbl)

    log("\n" + "=" * 62)
    log("✅ Complete")
    log("=" * 62)

if __name__ == "__main__":
    main()
