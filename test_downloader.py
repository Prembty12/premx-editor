
import os
import re
import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path("test-output")
ROOT.mkdir(exist_ok=True)

VIDEO_EXT = {
    ".mp4", ".mkv", ".webm", ".mov", ".ts", ".m4v", ".flv"
}

TESTS = {
    "YouTube": os.getenv("YOUTUBE_URL", "").strip(),
    "Instagram": os.getenv("INSTAGRAM_URL", "").strip(),
    "Facebook": os.getenv("FACEBOOK_URL", "").strip(),
}

def safe_host(url):
    try:
        return urlparse(url).hostname or "unknown"
    except Exception:
        return "unknown"

def valid_url(url):
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.hostname)

def find_videos(folder):
    return [
        f for f in Path(folder).rglob("*")
        if f.is_file()
        and f.suffix.lower() in VIDEO_EXT
        and f.stat().st_size > 2048
    ]

def run_engine(name, command, folder, timeout=180):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    print(f"\n[TEST] {name}")
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout
        )

        videos = find_videos(folder)

        if result.returncode == 0 and videos:
            size = sum(f.stat().st_size for f in videos)
            return {
                "engine": name,
                "status": "PASS",
                "files": [f.name for f in videos],
                "bytes": size
            }

        error = (result.stderr or result.stdout or "No video output")
        return {
            "engine": name,
            "status": "FAIL",
            "error": error[-1200:]
        }

    except subprocess.TimeoutExpired:
        videos = find_videos(folder)
        if videos:
            return {
                "engine": name,
                "status": "PARTIAL",
                "files": [f.name for f in videos],
                "note": "Timeout; partial output found"
            }
        return {
            "engine": name,
            "status": "TIMEOUT"
        }

    except Exception as e:
        return {
            "engine": name,
            "status": "ERROR",
            "error": str(e)
        }

def test_url(platform, url):
    results = []

    if not url:
        return [{
            "engine": "ALL",
            "status": "SKIPPED",
            "error": "URL not provided"
        }]

    if not valid_url(url):
        return [{
            "engine": "ALL",
            "status": "INVALID",
            "error": "Invalid HTTP/HTTPS URL"
        }]

    print(f"\n{'=' * 45}")
    print(f"PLATFORM: {platform} | HOST: {safe_host(url)}")
    print(f"{'=' * 45}")

    base = ROOT / platform.lower()

    # 1. LUX
    results.append(run_engine(
        "Lux",
        ["lux", "-o", str(base / "lux"), url],
        base / "lux"
    ))

    # 2. STREAMLINK
    results.append(run_engine(
        "Streamlink",
        [
            "streamlink",
            "--force",
            "--output", str(base / "streamlink.ts"),
            url,
            "1080p,best"
        ],
        base / "streamlink"
    ))

    # 3. GALLERY-DL
    results.append(run_engine(
        "gallery-dl",
        [
            "gallery-dl",
            "--directory", str(base / "gallery-dl"),
            "--no-input",
            url
        ],
        base / "gallery-dl"
    ))

    # 4. FFMPEG - direct media URLs only
    path = urlparse(url).path.lower()
    is_direct = any(
        path.endswith(ext)
        for ext in (".mp4", ".m3u8", ".ts", ".mkv", ".webm", ".mpd")
    )

    if is_direct:
        results.append(run_engine(
            "FFmpeg",
            [
                "ffmpeg", "-y",
                "-i", url,
                "-t", "30",
                "-map", "0:v:0",
                "-map", "0:a?",
                "-c", "copy",
                str(base / "ffmpeg-test.mp4")
            ],
            base / "ffmpeg",
            timeout=120
        ))
    else:
        results.append({
            "engine": "FFmpeg",
            "status": "SKIPPED",
            "error": "Page URL supplied, not a direct media URL"
        })

    return results

all_results = {}

for platform, url in TESTS.items():
    all_results[platform] = test_url(platform, url)

report = {
    "project": "Premx Smart Downloader",
    "mode": "TEST",
    "quality_target": "1080p",
    "yt_dlp": "DISABLED",
    "results": all_results
}

report_path = ROOT / "report.json"
report_path.write_text(
    json.dumps(report, indent=2),
    encoding="utf-8"
)

lines = [
    "# Premx Downloader Test Report",
    "",
    "| Platform | Engine | Result |",
    "|---|---|---|"
]

for platform, items in all_results.items():
    for item in items:
        lines.append(
            f"| {platform} | {item['engine']} | {item['status']} |"
        )

summary = "\n".join(lines)
print("\n" + summary)

summary_path = os.getenv("GITHUB_STEP_SUMMARY")
if summary_path:
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write(summary + "\n")

print("\nTEST COMPLETED")
