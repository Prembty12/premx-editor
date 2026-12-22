#!/bin/bash
# ==========================================
# FULLY AUTOMATED PIPELINE (CRON-SAFE & AUTO-RETRY)
# Sequential file scan + empty file skip
# ==========================================

set -u

BASE="."
API="https://graph.facebook.com/v24.0"
LINKS_DIR="game_links_editor"
POSTED_DIR="posted_links_editor"
FRAMES_DIR="temp_frames"
EMPTY_DIR="empty_links"

GAME_LINKS_DIR="$BASE/$LINKS_DIR"
POSTED_LINKS_DIR="$BASE/$POSTED_DIR"
mkdir -p "$GAME_LINKS_DIR" "$POSTED_LINKS_DIR" "$FRAMES_DIR" "$EMPTY_DIR" "logs"

# 🔒 Cron-safe lockfile (prevent overlapping runs)
LOCK_FILE="/tmp/gaming_pipeline.lock"
exec 200>"$LOCK_FILE"
if ! flock -n 200; then
    echo "🔒 Another instance is already running. Exiting."
    exit 1
fi

# 🔑 Validate required env vars
if [ -z "${PAGE_ACCESS_TOKEN:-}" ]; then
    echo "❌ PAGE_ACCESS_TOKEN missing. Exiting."
    exit 1
fi
DEFAULT_POST_MODE="${POST_MODE:-1}"
if [ "$DEFAULT_POST_MODE" != "2" ] && [ -z "${PAGE_ID:-}" ]; then
    echo "❌ PAGE_ID missing (required for mode $DEFAULT_POST_MODE). Exiting."
    exit 1
fi
if [ "$DEFAULT_POST_MODE" == "2" ] && [ -z "${IG_ID:-}" ]; then
    echo "❌ IG_ID missing (required for mode 2). Exiting."
    exit 1
fi

# 🔑 Gemini Keys Rotation System
GEMINI_KEYS=("${GEMINI_API_KEY_1:-}" "${GEMINI_API_KEY_2:-}" "${GEMINI_API_KEY_3:-}")

get_random_gemini_key() {
    local valid_keys=()
    for k in "${GEMINI_KEYS[@]}"; do
        [ -n "$k" ] && valid_keys+=("$k")
    done
    if [ ${#valid_keys[@]} -eq 0 ]; then
        echo "${GEMINI_API_KEY_1:-}"
    else
        echo "${valid_keys[$((RANDOM % ${#valid_keys[@]}))]}"
    fi
}

# ==========================================
# 1. 🔁 SEQUENTIAL FILE SCAN (NO RANDOM)
# ==========================================
shopt -s nullglob
GAME_FILES=("$GAME_LINKS_DIR"/*.txt)

if [ ${#GAME_FILES[@]} -eq 0 ]; then
    echo "⚠️ Koi unposted link file nahi mili!"
    exit 0
fi

# Sort alphabetically (deterministic order)
IFS=$'\n' SORTED_FILES=($(printf '%s\n' "${GAME_FILES[@]}" | sort))
unset IFS

TARGET_FILE=""
SELECTED_URL=""
SELECTED_LINE=""
SELECTED_GAME_NAME=""
FILE_NAME=""
FILE_COUNT=0
TOTAL_FILES=${#SORTED_FILES[@]}

for candidate in "${SORTED_FILES[@]}"; do
    FILE_COUNT=$((FILE_COUNT + 1))
    RAW_NAME=$(basename "$candidate")
    echo "📂 [$FILE_COUNT/$TOTAL_FILES] Checking: $RAW_NAME"

    PARSED_DATA=$(TARGET_FILE="$candidate" python3 -c "
import sys, json, os
target = os.environ.get('TARGET_FILE', '')
if not os.path.exists(target):
    print('{}'); sys.exit(0)
with open(target, 'r', encoding='utf-8', errors='ignore') as f:
    content = f.read()
lines = [l.strip() for l in content.split('\n') if l.strip()]
if not lines:
    print('{}'); sys.exit(0)
valid_pairs = []
for line in lines:
    if 'http://' in line or 'https://' in line:
        url = ''
        for p in line.split():
            if p.startswith('http://') or p.startswith('https://'):
                url = p; break
        if url:
            title = line.replace(url, '').replace('| Link:', '').replace('|', '').strip()
            if not title:
                title = os.path.basename(url).split('?')[0]
            valid_pairs.append({'title': title, 'url': url, 'raw': line})
if not valid_pairs:
    print('{}'); sys.exit(0)
chosen = valid_pairs[0]   # ← LINE-BY-LINE (first valid line)
print(json.dumps(chosen))
")

    CAND_URL=$(printf '%s' "$PARSED_DATA" | python3 -c "import sys,json; print(json.load(sys.stdin).get('url',''))" 2>/dev/null)

    if [ -n "$CAND_URL" ]; then
        TARGET_FILE="$candidate"
        SELECTED_URL="$CAND_URL"
        FILE_NAME=$(printf '%s' "$PARSED_DATA" | python3 -c "import sys,json; print(json.load(sys.stdin).get('title',''))" 2>/dev/null)
        SELECTED_LINE=$(printf '%s' "$PARSED_DATA" | python3 -c "import sys,json; print(json.load(sys.stdin).get('raw',''))" 2>/dev/null)
        SELECTED_GAME_NAME="${RAW_NAME%_uploaded_links.txt}"
        SELECTED_GAME_NAME="${SELECTED_GAME_NAME%.txt}"
        echo "✅ Valid link mila: $SELECTED_URL"
        echo "🎮 Selected game: $SELECTED_GAME_NAME"
        break
    else
        echo "⏭️  Empty/invalid — moving to $EMPTY_DIR and trying next file..."
        mv "$candidate" "$EMPTY_DIR/" 2>/dev/null || true
    fi
done

if [ -z "$SELECTED_URL" ] || [ -z "$TARGET_FILE" ]; then
    echo "⚠️ Saari $TOTAL_FILES files check kar li — koi bhi valid link nahi mila!"
    exit 0
fi

GAME_POSTED_LOG="$POSTED_LINKS_DIR/${SELECTED_GAME_NAME}_posted_links_editor.txt"

# ==========================================
# 2. ⏳ 3-HOUR GAP CHECK (after valid link found)
# ==========================================
if [ "$DEFAULT_POST_MODE" != "2" ] && [ -n "${PAGE_ID:-}" ]; then
    echo "🔍 Checking last post time on Facebook Page..."
    LAST_POST_CHECK=$(python3 -c "
import requests
from datetime import datetime, timezone
page_id = '$PAGE_ID'
token = '$PAGE_ACCESS_TOKEN'
url = f'https://graph.facebook.com/v24.0/{page_id}/feed?access_token={token}&limit=1'
try:
    res = requests.get(url, timeout=15).json()
    if 'data' in res and len(res['data']) > 0:
        t = datetime.strptime(res['data'][0]['created_time'], '%Y-%m-%dT%H:%M:%S%z')
        print(f\"LAST_POST_HOURS:{(datetime.now(timezone.utc) - t).total_seconds()/3600}\")
    else:
        print('LAST_POST_HOURS:999')
except Exception as e:
    print(f'ERROR:{e}')
    print('LAST_POST_HOURS:999')
")
    HOURS_AGO=$(echo "$LAST_POST_CHECK" | grep "LAST_POST_HOURS" | cut -d':' -f2)
    if [ -n "$HOURS_AGO" ]; then
        IS_LESS=$(python3 -c "print('yes' if float('$HOURS_AGO') < 3.0 else 'no')")
        if [ "$IS_LESS" == "yes" ]; then
            rem_time=$(python3 -c "print(round(3.0 - float('$HOURS_AGO'), 2))")
            echo "⏳ 3 ghante ka gap poora nahi hua ($HOURS_AGO h ago). $rem_time h baad try karein."
            exit 0
        else
            echo "✅ Gap poora ($HOURS_AGO h ago). Posting allowed."
        fi
    fi
fi

# ==========================================
# 3. 📸 30 DYNAMIC FRAMES & 5x6 GRID
# ==========================================
CURRENT_GEMINI_KEY=$(get_random_gemini_key)
rm -f "$FRAMES_DIR"/*.jpg

echo "📸 Extracting 30 dynamic frames..."
DURATION=$(ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 "$SELECTED_URL")
DURATION=${DURATION%.*}
if [ -z "$DURATION" ] || [ "$DURATION" -le 0 ]; then DURATION=1; fi

NUM_FRAMES=30
interval=$((DURATION / NUM_FRAMES))
[ "$interval" -lt 1 ] && interval=1

timestamps=()
for ((i=1; i<=NUM_FRAMES; i++)); do
    t=$(( (i - 1) * interval ))
    if [ "$t" -ge "$DURATION" ]; then
        t=$((DURATION - 1)); [ "$t" -lt 0 ] && t=0
    fi
    min=$((t / 60)); sec=$((t % 60))
    timestamps+=($(printf "00:%02d:%02d" $min $sec))
done

for i in "${!timestamps[@]}"; do
    idx=$((i+1)); ts="${timestamps[$i]}"
    fp="$FRAMES_DIR/frame_$idx.jpg"
    ffmpeg -y -ss "$ts" -i "$SELECTED_URL" -vframes 1 -q:v 2 "$fp" -loglevel error
    if [ ! -s "$fp" ]; then
        ffmpeg -y -ss "00:00:01" -i "$SELECTED_URL" -vframes 1 -q:v 2 "$fp" -loglevel error
    fi
done

GRID_PATH="$FRAMES_DIR/merged_30_grid_screenshot.jpg"
echo "🧩 Merging into 5x6 grid..."
python3 - <<PYEOF
import os
try:
    from PIL import Image, ImageDraw
except ImportError:
    import subprocess
    subprocess.run(["pip", "install", "Pillow"], check=True)
    from PIL import Image, ImageDraw

frames_dir = '$FRAMES_DIR'
grid_path = '$GRID_PATH'
timestamps = "${timestamps[*]}".split()
num_frames = $NUM_FRAMES

for i, ts in enumerate(timestamps):
    fp = os.path.join(frames_dir, f'frame_{i+1}.jpg')
    if os.path.exists(fp) and os.path.getsize(fp) > 0:
        try:
            im = Image.open(fp).resize((432, 640))
            d = ImageDraw.Draw(im)
            d.rectangle([10, 10, 130, 50], fill=(0,0,0))
            d.text((15, 18), ts, fill=(255,255,255))
            im.save(fp, 'JPEG', quality=85)
        except Exception:
            pass

images = []
for i in range(1, 31):
    fp = os.path.join(frames_dir, f'frame_{i}.jpg')
    if i <= num_frames and os.path.exists(fp) and os.path.getsize(fp) > 0:
        try: im = Image.open(fp)
        except Exception: im = Image.new('RGB', (432,640), (0,0,0))
    else:
        im = Image.new('RGB', (432,640), (0,0,0))
    images.append(im)

grid = Image.new('RGB', (2160, 3840))
for idx, im in enumerate(images):
    grid.paste(im, ((idx % 5) * 432, (idx // 5) * 640))
grid.save(grid_path, 'JPEG', quality=85)
print('✅ Grid created (5x6, 9:16)!')
PYEOF

# ==========================================
# 4. 🤖 GEMINI TITLE GENERATION
# ==========================================
AI_TITLE=""
MAX_RETRIES=4
UPLOADED_FILE_NAME=""

for ((attempt=1; attempt<=MAX_RETRIES; attempt++)); do
    CURRENT_GEMINI_KEY=$(get_random_gemini_key)
    echo "🤖 Gemini attempt $attempt/$MAX_RETRIES..."

    if [ -f "$GRID_PATH" ]; then
        FILE_SIZE=$(wc -c < "$GRID_PATH")
        upload_res=$(curl -s -D - -X POST "https://generativelanguage.googleapis.com/upload/v1beta/files?key=$CURRENT_GEMINI_KEY" \
          -H "X-Goog-Upload-Protocol: resumable" \
          -H "X-Goog-Upload-Command: start" \
          -H "X-Goog-Upload-Header-Content-Length: $FILE_SIZE" \
          -H "X-Goog-Upload-Header-Content-Type: image/jpeg" \
          -H "Content-Type: application/json" \
          -d '{"file": {"display_name": "GridScreenshot"}}')

        gemini_upload_url=$(echo "$upload_res" | grep -i "x-goog-upload-url:" | tr -d '\r' | cut -d' ' -f2)

        if [ -n "$gemini_upload_url" ]; then
            finalize_res=$(curl -s -X POST "$gemini_upload_url" \
              -H "X-Goog-Upload-Protocol: resumable" \
              -H "X-Goog-Upload-Command: upload, finalize" \
              -H "X-Goog-Upload-Offset: 0" \
              -H "Content-Length: $FILE_SIZE" \
              --data-binary "@$GRID_PATH")

            file_uri=$(echo "$finalize_res" | jq -r '.file.uri // empty')
            UPLOADED_FILE_NAME=$(echo "$file_uri" | awk -F'/' '{print $NF}')

            if [ -n "$file_uri" ]; then
                state=""
                for _ in {1..10}; do
                    state=$(curl -s "https://generativelanguage.googleapis.com/v1beta/files/$UPLOADED_FILE_NAME?key=$CURRENT_GEMINI_KEY" | jq -r '.state // empty')
                    [ "$state" = "ACTIVE" ] && break
                    [ "$state" = "FAILED" ] && break
                    sleep 1
                done

                if [ "$state" = "ACTIVE" ]; then
                    prompt_text="Analyze the provided 9:16 gaming screenshot/grid as a visual preview of the actual video.

Your task is to identify the MOST VIRAL, VIDEO-RELEVANT moment visible across the screenshot.

Do not simply describe. Understand the scene and turn the most interesting visual situation into a short, curiosity-driven Facebook/Instagram Reels hook.

VISUAL ANALYSIS: Examine main character action, enemy positions, weapons/combat, reactions, environment, tactical positioning, what happened BEFORE/AFTER, sudden changes between frames, suspense, unexpected situations, payoff, the single strongest scroll-stopping moment. Only use visual details present. Do not assume music/audio/hidden context.

VIDEO-RELATED HOOK: Title must connect to what viewer will SEE in the video. Create curiosity: what's about to happen, what did character notice, enemy mistake, unexpected move, satisfying/surprising/tense angle.

Use strongest angle: curiosity, suspense, unexpected action, funny, tactical play, perfect timing, enemy mistake, close call, sudden change, reaction, 200 IQ play, overpowered, revenge arc, glitch, barely survived, flex moment, hidden secret, mind games, noob to pro, desperate measures, bait and switch, god tier aim, ultimate troll, pure luck, last second save, sneak attack, karma, underdog, rage quit, impossible odds, one-shot, ultimate disrespect, anime moment, hero entry, panic mode, silent killer, epic comeback, masterclass, flawless victory, instant regret, unreal physics, final boss vibe, gameplay story or POV.

TITLE STYLE: Natural attention-grabbing line or question when it fits. Short, natural, conversational. Slightly imperfect is okay. Avoid polished/cinematic/AI-sounding. Use simple gamer English. Light humor only when gameplay supports it. Viral from actual moment, not forced clickbait. Use visible subtitles/on-screen text as context. 6–10 words preferred, 25 max.

AVOID GENERIC: 'They Never Saw This Coming', 'Nobody Expected This', 'You Won't Believe', 'This Changed Everything', 'Wait For It', 'Insane Moment', 'Epic Moment'.
AVOID BORING: 'Holding the sniper', 'Walking toward', 'Running through', 'Looking at', 'Moving into position'.

If multiple frames show a sequence, treat as ONE video moment.

Internally generate several hooks, compare for viral potential, curiosity, relevance, accuracy, impact, specificity, shortness — then output ONLY the strongest.

STRICT OUTPUT: ONLY ONE title. No hashtags, no #, no quotes, no numbering, no bullets, no explanation. Do not mention game name, file numbers, screenshot/image/grid/frames. 1–3 relevant emojis at end. No punctuation. Never use danger emojis (☠️💀🔪🔫🩸).

FINAL RESPONSE: ONLY THE SINGLE VIRAL TITLE STRING."

                    payload=$(jq -n \
                      --arg uri "$file_uri" \
                      --arg mime "image/jpeg" \
                      --arg ptext "$prompt_text" \
                      '{contents: [{parts: [{file_data: {file_uri: $uri, mime_type: $mime}}, {text: $ptext}]}]}')

                    gemini_resp=$(curl -s -X POST -H "Content-Type: application/json" \
                      "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=$CURRENT_GEMINI_KEY" \
                      -d "$payload")

                    AI_TITLE=$(echo "$gemini_resp" | jq -r '.candidates[0].content.parts[0].text // empty' | tr -d '"' | xargs)

                    # 🧹 Cleanup uploaded file
                    curl -s -X DELETE "https://generativelanguage.googleapis.com/v1beta/files/$UPLOADED_FILE_NAME?key=$CURRENT_GEMINI_KEY" >/dev/null
                    UPLOADED_FILE_NAME=""
                fi
            fi
        fi
    fi

    if [ -n "$AI_TITLE" ] && [ "$AI_TITLE" != "null" ]; then
        echo "✅ Title generated!"
        break
    else
        echo "⚠️ Attempt $attempt failed. Retrying with new key..."
        AI_TITLE=""
        sleep 5
    fi
done

if [ -z "$AI_TITLE" ] || [ "$AI_TITLE" == "null" ]; then
    AI_TITLE="Another round of this game 🎮"
fi

# Safe hashtag
SAFE_TAG=$(printf '%s' "$SELECTED_GAME_NAME" | tr -cd '[:alnum:]' | tr '[:upper:]' '[:lower:]')
CAPTION="$AI_TITLE

#videogames #gamingcommunity #gaming #${SAFE_TAG} #gamingreels #reels"
echo "📝 Title: $AI_TITLE"

# ==========================================
# 5. 🚀 PLATFORM UPLOAD
# ==========================================
POST_MODE="$DEFAULT_POST_MODE"
echo "🚀 Posting Mode: $POST_MODE (1: Both, 2: Insta, 3: FB)"

PUBLISH_ID=""
FB_POST_ID=""

# --- A. Instagram Reels ---
if [ "$POST_MODE" == "1" ] || [ "$POST_MODE" == "2" ]; then
    if [ -n "${PAGE_ACCESS_TOKEN:-}" ] && [ -n "${IG_ID:-}" ]; then
        echo "🚀 Uploading to Instagram Reels..."
        CONTAINER_RES=$(curl -s -X POST "$API/$IG_ID/media" \
          --data-urlencode "media_type=REELS" \
          --data-urlencode "video_url=$SELECTED_URL" \
          --data-urlencode "caption=$CAPTION" \
          --data-urlencode "access_token=$PAGE_ACCESS_TOKEN")

        CREATION_ID=$(echo "$CONTAINER_RES" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null)

        if [ -n "$CREATION_ID" ] && [ "$CREATION_ID" != "None" ]; then
            echo "⏳ Container $CREATION_ID. Polling..."
            for i in {1..45}; do
                sleep 5
                STATUS_RES=$(curl -s "$API/$CREATION_ID?fields=status_code,status&access_token=$PAGE_ACCESS_TOKEN")
                STATUS_CODE=$(echo "$STATUS_RES" | python3 -c "import sys,json; print(json.load(sys.stdin).get('status_code',''))" 2>/dev/null)
                [ "$STATUS_CODE" == "FINISHED" ] && { echo "✅ Processing done"; break; }
                echo "⏳ Status: $STATUS_CODE"
            done

            PUBLISH_RES=$(curl -s -X POST "$API/$IG_ID/media_publish" \
              -d "creation_id=$CREATION_ID" \
              -d "access_token=$PAGE_ACCESS_TOKEN")
            PUBLISH_ID=$(echo "$PUBLISH_RES" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null)

            if [ -n "$PUBLISH_ID" ] && [ "$PUBLISH_ID" != "None" ]; then
                echo "🎉 Instagram published! ID: $PUBLISH_ID"
            else
                echo "❌ IG publish failed"
            fi
        fi
    fi
fi

# --- B. Facebook Page ---
if [ "$POST_MODE" == "1" ] || [ "$POST_MODE" == "3" ]; then
    if [ -n "${PAGE_ACCESS_TOKEN:-}" ] && [ -n "${PAGE_ID:-}" ]; then
        echo "🚀 Uploading to Facebook Page..."
        FB_RES=$(curl -s -X POST "$API/$PAGE_ID/videos" \
          --data-urlencode "file_url=$SELECTED_URL" \
          --data-urlencode "description=$CAPTION" \
          --data-urlencode "access_token=$PAGE_ACCESS_TOKEN")
        FB_POST_ID=$(echo "$FB_RES" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null)

        if [ -n "$FB_POST_ID" ] && [ "$FB_POST_ID" != "None" ]; then
            echo "🎉 Facebook published! Video ID: $FB_POST_ID"
        else
            echo "❌ FB publish failed"
        fi
    fi
fi

# ==========================================
# 6. 📊 INSIGHTS
# ==========================================
if [ -n "$PUBLISH_ID" ] && [ "$PUBLISH_ID" != "None" ]; then
    echo "📊 Fetching IG insights..."
    curl -s "$API/$PUBLISH_ID/insights?metric=clips_reels_play_count,clips_reels_total_interactions,likes,comments&access_token=$PAGE_ACCESS_TOKEN" > "logs/insight_$PUBLISH_ID.json"
fi

# ==========================================
# 7. 📁 FILE SYNC (safe — no python string injection)
# ==========================================
ACTIVE_ID="${PUBLISH_ID:-$FB_POST_ID}"

if [ -n "$ACTIVE_ID" ] && [ "$ACTIVE_ID" != "None" ]; then
    TARGET_FILE="$TARGET_FILE" \
    GAME_POSTED_LOG="$GAME_POSTED_LOG" \
    SELECTED_URL="$SELECTED_URL" \
    ACTIVE_ID="$ACTIVE_ID" \
    python3 - <<'PYEOF'
import os
target_file = os.environ['TARGET_FILE']
posted_log  = os.environ['GAME_POSTED_LOG']
selected_url = os.environ['SELECTED_URL']
act_id = os.environ['ACTIVE_ID']

with open(target_file, 'r', encoding='utf-8', errors='ignore') as f:
    lines = f.read().splitlines()

# Remove the line containing selected_url
remaining = [l for l in lines if selected_url not in l]

with open(target_file, 'w', encoding='utf-8') as f:
    f.write('\n'.join(remaining).strip() + '\n\n')

os.makedirs(os.path.dirname(posted_log), exist_ok=True)
with open(posted_log, 'a', encoding='utf-8') as f:
    f.write(f'{selected_url}\nVideo id : {act_id}\n\n')

print('✅ Link shifted to posted folder!')
PYEOF
else
    echo "⚠️ No post ID from platforms — skipping file sync."
fi

echo "🏁 Pipeline finished."
