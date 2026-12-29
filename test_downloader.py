
import os
import json
import time
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

BASE = Path("test-output")
BASE.mkdir(exist_ok=True)

TIMEOUT = 240
REPORT = {
    "project": "Premx Smart Downloader",
    "mode": "TEST",
    "quality_target": "1080p",
    "yt_dlp": "DISABLED",
    "results": {}
}

URLS = {
    "YouTube": os.getenv("YOUTUBE_URL", "").strip(),
    "Instagram": os.getenv("INSTAGRAM_URL", "").strip(),
    "Facebook": os.getenv("FACEBOOK_URL", "").strip(),
    "Direct": os.getenv("DIRECT_URL", "").strip()
}

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ts"
}


def run_command(command, timeout=TIMEOUT):
    start = time.time()

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout
        )

        return {
            "returncode": result.returncode,
            "stdout": result.stdout or "",
            "stderr": result.stderr or "",
            "duration": round(time.time() - start, 2),
            "timeout": False
        }

    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": -1,
            "stdout": str(exc.stdout or ""),
            "stderr": str(exc.stderr or ""),
            "duration": round(time.time() - start, 2),
            "timeout": True
        }

    except Exception as exc:
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": str(exc),
            "duration": round(time.time() - start, 2),
            "timeout": False
        }


def save_log(folder, result):
    folder.mkdir(parents=True, exist_ok=True)

    log = (
        "STDOUT:\n" + result["stdout"] +
        "\n\nSTDERR:\n" + result["stderr"]
    )

    (folder / "engine.log").write_text(
        log, encoding="utf-8"
    )


def find_media(folder):
    files = []

    for path in folder.rglob("*"):
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
            if path.stat().st_size > 2048:
                files.append(path)

    return files


def verify_video(path):
    result = run_command([
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height",
        "-of", "json",
        str(path)
    ], timeout=30)

    if result["returncode"] != 0:
        return None

    try:
        data = json.loads(result["stdout"])
        streams = data.get("streams", [])

        if not streams:
            return None

        return streams[0]

    except Exception:
        return None


def finish_engine(engine, folder, result):
    save_log(folder, result)
    files = find_media(folder)

    verified = []

    for file in files:
        info = verify_video(file)

        if info:
            verified.append({
                "file": str(file),
                "size_mb": round(file.stat().st_size / 1048576, 2),
                "width": info.get("width"),
                "height": info.get("height"),
                "codec": info.get("codec_name")
            })

    if result["timeout"]:
        status = "TIMEOUT"
    elif verified:
        status = "PASS"
    elif files:
        status = "PARTIAL"
    else:
        status = "FAIL"

    return {
        "engine": engine,
        "status": status,
        "duration_seconds": result["duration"],
        "files": verified,
        "error": (
            result["stderr"] or result["stdout"]
        )[-6000:] if status != "PASS" else ""
    }


def skipped(engine, reason):
    return {
        "engine": engine,
        "status": "SKIPPED",
        "error": reason
    }


def test_lux(url, folder):
    folder.mkdir(parents=True, exist_ok=True)

    result = run_command([
        "lux",
        "-o", str(folder),
        url
    ])

    return finish_engine("Lux", folder, result)


def test_streamlink(url, folder):
    folder.mkdir(parents=True, exist_ok=True)

    check = run_command([
        "streamlink",
        "--can-handle-url",
        url
    ], timeout=45)

    if check["returncode"] != 0:
        save_log(folder, check)
        return skipped(
            "Streamlink",
            "No installed Streamlink plugin can handle this URL. See engine.log."
        )

    output = folder / "streamlink.ts"

    result = run_command([
        "streamlink",
        url,
        "1080p,best",
        "--output", str(output)
    ])

    return finish_engine("Streamlink", folder, result)


def test_gallery(url, folder, platform):
    folder.mkdir(parents=True, exist_ok=True)

    host = urlparse(url).netloc.lower()

    if "youtube.com" in host or "youtu.be" in host:
        return skipped(
            "gallery-dl",
            "YouTube URL is not supported by this gallery-dl test."
        )

    result = run_command([
        "gallery-dl",
        "--directory", str(folder),
        url
    ])

    return finish_engine("gallery-dl", folder, result)


def test_ffmpeg(url, folder):
    folder.mkdir(parents=True, exist_ok=True)

    path = urlparse(url).path.lower()
    allowed = (
        ".mp4", ".m3u8", ".ts", ".mkv",
        ".webm", ".mov", ".mpd"
    )

    if not any(path.endswith(ext) for ext in allowed):
        return skipped(
            "FFmpeg",
            "Not a recognized direct media URL. Page URLs are not supported."
        )

    output = folder / "ffmpeg-test.mp4"

    result = run_command([
        "ffmpeg",
        "-y",
        "-nostdin",
        "-rw_timeout", "15000000",
        "-i", url,
        "-map", "0:v:0?",
        "-map", "0:a:0?",
        "-c", "copy",
        "-movflags", "+faststart",
        str(output)
    ])

    return finish_engine("FFmpeg", folder, result)


def test_platform(platform, url):
    print(f"\nTesting {platform}: {url}")

    if not url:
        REPORT["results"][platform] = [{
            "engine": "ALL",
            "status": "SKIPPED",
            "error": "URL not provided"
        }]
        return

    safe_name = platform.lower()
    results = []

    engines = [
        ("Lux", lambda: test_lux(
            url, BASE / safe_name / "lux"
        )),
        ("Streamlink", lambda: test_streamlink(
            url, BASE / safe_name / "streamlink"
        )),
        ("gallery-dl", lambda: test_gallery(
            url, BASE / safe_name / "gallery-dl", platform
        )),
        ("FFmpeg", lambda: test_ffmpeg(
            url, BASE / safe_name / "ffmpeg"
        ))
    ]

    for name, action in engines:
        print(f"  -> {name}")

        try:
            result = action()
        except Exception as exc:
            result = {
                "engine": name,
                "status": "FAIL",
                "error": str(exc)
            }

        results.append(result)
        print(f"     {result['status']}")

    REPORT["results"][platform] = results


def main():
    for platform, url in URLS.items():
        test_platform(platform, url)

    report_path = BASE / "report.json"
    report_path.write_text(
        json.dumps(REPORT, indent=2),
        encoding="utf-8"
    )

    print("\n========== PREMX TEST REPORT ==========")
    print(json.dumps(REPORT, indent=2))
    print("\nReport saved:", report_path)

    try:
        summary = ["## Premx Smart Downloader Test"]
        for platform, results in REPORT["results"].items():
            summary.append(f"\n### {platform}")

            for item in results:
                summary.append(
                    f"- **{item['engine']}**: {item['status']}"
                )

        github_summary = os.getenv("GITHUB_STEP_SUMMARY")

        if github_summary:
            with open(github_summary, "a", encoding="utf-8") as f:
                f.write("\n".join(summary) + "\n")

    except Exception:
        pass


if __name__ == "__main__":
    main()
