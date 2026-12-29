
import os
import sys
import json
import time
import base64
import shutil
import tempfile
import subprocess

from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests


# ==========================================
# PREMX SMART DOWNLOADER V3.0
# TEST MODE - NO YT-DLP
# ==========================================

PROJECT = "Premx Smart Downloader"
QUALITY = "BEST_AVAILABLE"
TIMEOUT = 300

BASE = Path("test-output")
BASE.mkdir(parents=True, exist_ok=True)

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".mov",
    ".m4v", ".ts", ".m4s", ".flv"
}

REPORT = {
    "project": PROJECT,
    "version": "3.0",
    "mode": "TEST",
    "quality_target": QUALITY,
    "yt_dlp": "DISABLED",
    "results": {}
}

URLS = {
    "YouTube": os.getenv("YOUTUBE_URL", "").strip(),
    "Instagram": os.getenv("INSTAGRAM_URL", "").strip(),
    "Facebook": os.getenv("FACEBOOK_URL", "").strip(),
    "Direct": os.getenv("DIRECT_URL", "").strip()
}


# ==========================================
# COMMAND RUNNER
# ==========================================

def run_command(command, timeout=TIMEOUT):

    started = time.time()

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout
        )

        return {
            "returncode": result.returncode,
            "stdout": result.stdout or "",
            "stderr": result.stderr or "",
            "duration": round(time.time() - started, 2),
            "timeout": False
        }

    except subprocess.TimeoutExpired as exc:

        return {
            "returncode": -1,
            "stdout": str(exc.stdout or ""),
            "stderr": str(exc.stderr or ""),
            "duration": round(time.time() - started, 2),
            "timeout": True
        }

    except Exception as exc:

        return {
            "returncode": -1,
            "stdout": "",
            "stderr": str(exc),
            "duration": round(time.time() - started, 2),
            "timeout": False
        }


# ==========================================
# LOGGING
# ==========================================

def save_log(folder, result):

    folder.mkdir(parents=True, exist_ok=True)

    content = (
        "COMMAND RESULT\n"
        f"RETURN CODE: {result['returncode']}\n"
        f"TIMEOUT: {result['timeout']}\n"
        f"DURATION: {result['duration']}\n\n"
        "========== STDOUT ==========\n"
        + result["stdout"]
        + "\n========== STDERR ==========\n"
        + result["stderr"]
    )

    (folder / "engine.log").write_text(
        content,
        encoding="utf-8"
    )


# ==========================================
# VIDEO VALIDATION
# ==========================================

def find_media(folder):

    found = []

    if not folder.exists():
        return found

    for file in folder.rglob("*"):

        if not file.is_file():
            continue

        if file.suffix.lower() not in VIDEO_EXTENSIONS:
            continue

        if file.stat().st_size < 2048:
            continue

        found.append(file)

    return found


def verify_video(file):

    result = run_command([
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "stream=codec_name,width,height",
        "-of", "json",
        str(file)
    ], timeout=30)

    if result["returncode"] != 0:
        return None

    try:
        data = json.loads(result["stdout"])
        streams = data.get("streams", [])

        if not streams:
            return None

        stream = streams[0]

        width = stream.get("width", 0)
        height = stream.get("height", 0)

        if not width or not height:
            return None

        return {
            "width": width,
            "height": height,
            "resolution": f"{width}x{height}",
            "codec": stream.get("codec_name", "unknown"),
            "is_1080p_or_higher": (
                width >= 1920 or height >= 1080
            )
        }

    except Exception:
        return None


# ==========================================
# ENGINE RESULT
# ==========================================

def finish_engine(engine, folder, result):

    save_log(folder, result)

    files = find_media(folder)
    verified = []

    for file in files:

        info = verify_video(file)

        if info:

            verified.append({
                "file": str(file),
                "size_mb": round(
                    file.stat().st_size / 1048576, 2
                ),
                **info
            })

    if result["timeout"]:
        status = "TIMEOUT"

    elif verified:
        status = "PASS"

    elif files:
        status = "PARTIAL"

    else:
        status = "FAIL"

    error = ""

    if status != "PASS":
        error = (
            result["stderr"] or result["stdout"]
        )[-6000:]

    return {
        "engine": engine,
        "status": status,
        "duration_seconds": result["duration"],
        "files": verified,
        "error": error
    }


def skipped(engine, reason):

    return {
        "engine": engine,
        "status": "SKIPPED",
        "error": reason
    }


# ==========================================
# URL VALIDATION / FACEBOOK REDIRECT
# ==========================================

def valid_url(url):

    try:
        parsed = urlparse(url)

        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.netloc)
        )

    except Exception:
        return False


def resolve_url(url):

    if not valid_url(url):
        return url

    try:

        response = requests.get(
            url,
            allow_redirects=True,
            timeout=20,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) "
                    "AppleWebKit/537.36 "
                    "(KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"
                )
            }
        )

        final_url = response.url
        response.close()

        return final_url or url

    except requests.RequestException:
        return url


# ==========================================
# LUX ENGINE
# ==========================================

def test_lux(url, folder):

    folder.mkdir(parents=True, exist_ok=True)

    result = run_command([
        "lux",
        "-o", str(folder),
        url
    ], timeout=TIMEOUT)

    return finish_engine("Lux", folder, result)


# ==========================================
# STREAMLINK ENGINE
# ==========================================

def test_streamlink(url, folder, platform):

    folder.mkdir(parents=True, exist_ok=True)

    if platform == "Instagram":

        return skipped(
            "Streamlink",
            "Instagram is tested with gallery-dl."
        )

    check = run_command([
        "streamlink",
        "--can-handle-url",
        url
    ], timeout=45)

    if check["returncode"] != 0:

        save_log(folder, check)

        return skipped(
            "Streamlink",
            "No matching Streamlink plugin."
        )

    output = folder / "best-quality.ts"

    result = run_command([
        "streamlink",
        "--retry-streams", "3",
        "--retry-max", "3",
        "--retry-open", "2",
        url,
        "best",
        "--output", str(output)
    ], timeout=TIMEOUT)

    return finish_engine(
        "Streamlink", folder, result
    )


# ==========================================
# GALLERY-DL ENGINE
# ==========================================

def test_gallery(url, folder, platform):

    folder.mkdir(parents=True, exist_ok=True)

    if platform != "Instagram":

        return skipped(
            "gallery-dl",
            "This test uses gallery-dl for Instagram."
        )

    command = [
        "gallery-dl",
        "--directory", str(folder)
    ]

    cookie_file = None

    encoded = os.getenv(
        "INSTAGRAM_COOKIES_B64", ""
    ).strip()

    try:

        if encoded:

            cookie_data = base64.b64decode(
                encoded,
                validate=True
            )

            with tempfile.NamedTemporaryFile(
                prefix="premx-instagram-",
                suffix=".txt",
                delete=False
            ) as temp:

                temp.write(cookie_data)
                cookie_file = Path(temp.name)

            command.extend([
                "--cookies",
                str(cookie_file)
            ])

        command.append(url)

        result = run_command(
            command,
            timeout=TIMEOUT
        )

    except Exception as exc:

        result = {
            "returncode": -1,
            "stdout": "",
            "stderr": str(exc),
            "duration": 0,
            "timeout": False
        }

    finally:

        if cookie_file and cookie_file.exists():
            cookie_file.unlink()

    return finish_engine(
        "gallery-dl", folder, result
    )


# ==========================================
# FFMPEG DIRECT MEDIA ENGINE
# ==========================================

def test_ffmpeg(url, folder):

    folder.mkdir(parents=True, exist_ok=True)

    if not valid_url(url):

        return skipped(
            "FFmpeg",
            "Invalid direct media URL."
        )

    path = urlparse(url).path.lower()

    allowed = (
        ".mp4", ".m3u8", ".ts",
        ".mkv", ".webm", ".mov", ".mpd"
    )

    if not any(path.endswith(ext) for ext in allowed):

        return skipped(
            "FFmpeg",
            "Page URL supplied. Direct media URL required."
        )

    output = folder / "direct-best.mp4"

    result = run_command([
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel", "warning",
        "-rw_timeout", "20000000",
        "-i", url,
        "-map", "0:v:0?",
        "-map", "0:a:0?",
        "-c", "copy",
        "-movflags", "+faststart",
        str(output)
    ], timeout=TIMEOUT)

    return finish_engine(
        "FFmpeg", folder, result
    )


# ==========================================
# PLATFORM TEST ROUTING
# ==========================================

def test_platform(platform, original_url):

    print(f"\nTesting {platform}")

    if not original_url:

        REPORT["results"][platform] = [{
            "engine": "ALL",
            "status": "SKIPPED",
            "error": "URL not provided"
        }]

        return

    if not valid_url(original_url):

        REPORT["results"][platform] = [{
            "engine": "ALL",
            "status": "FAIL",
            "error": "Invalid URL"
        }]

        return

    url = original_url

    if platform == "Facebook":

        url = resolve_url(original_url)

    root = BASE / platform.lower()

    if platform == "YouTube":

        engines = [
            ("Lux", lambda: test_lux(
                url, root / "lux"
            )),
            ("Streamlink", lambda: test_streamlink(
                url, root / "streamlink", platform
            )),
            ("gallery-dl", lambda: skipped(
                "gallery-dl",
                "YouTube is not tested by gallery-dl."
            )),
            ("FFmpeg", lambda: test_ffmpeg(
                url, root / "ffmpeg"
            ))
        ]

    elif platform == "Instagram":

        engines = [
            ("gallery-dl", lambda: test_gallery(
                url, root / "gallery-dl", platform
            )),
            ("Lux", lambda: test_lux(
                url, root / "lux"
            )),
            ("Streamlink", lambda: test_streamlink(
                url, root / "streamlink", platform
            )),
            ("FFmpeg", lambda: test_ffmpeg(
                url, root / "ffmpeg"
            ))
        ]

    elif platform == "Facebook":

        engines = [
            ("Streamlink", lambda: test_streamlink(
                url, root / "streamlink", platform
            )),
            ("Lux", lambda: test_lux(
                url, root / "lux"
            )),
            ("gallery-dl", lambda: test_gallery(
                url, root / "gallery-dl", platform
            )),
            ("FFmpeg", lambda: test_ffmpeg(
                url, root / "ffmpeg"
            ))
        ]

    else:

        engines = [
            ("FFmpeg", lambda: test_ffmpeg(
                url, root / "ffmpeg"
            ))
        ]

    results = []

    for name, action in engines:

        print(f"\n[{platform}] Testing {name}")

        try:
            result = action()

        except Exception as exc:

            result = {
                "engine": name,
                "status": "FAIL",
                "error": str(exc)
            }

        results.append(result)

        print(
            f"[{platform}] {name}: "
            f"{result['status']}"
        )

    REPORT["results"][platform] = results


# ==========================================
# MAIN
# ==========================================

def main():

    for platform, url in URLS.items():

        test_platform(platform, url)

    report_path = BASE / "report.json"

    report_path.write_text(
        json.dumps(REPORT, indent=2),
        encoding="utf-8"
    )

    print("\n========== PREMX REPORT ==========")

    print(
        json.dumps(REPORT, indent=2)
    )

    print(
        f"\nReport saved: {report_path}"
    )

    summary = [
        "## Premx Smart Downloader v3.0",
        "",
        "**Quality:** Best available",
        "**yt-dlp:** Disabled",
        ""
    ]

    for platform, results in REPORT["results"].items():

        summary.append(f"### {platform}")

        for item in results:

            summary.append(
                f"- {item['engine']}: "
                f"**{item['status']}**"
            )

            for file in item.get("files", []):

                summary.append(
                    f"  - {file['resolution']} "
                    f"({file['size_mb']} MB)"
                )

    github_summary = os.getenv(
        "GITHUB_STEP_SUMMARY"
    )

    if github_summary:

        with open(
            github_summary,
            "a",
            encoding="utf-8"
        ) as file:

            file.write("\n".join(summary) + "\n")


if __name__ == "__main__":
    main()
