name: Master Direct Streamer 2

on:
  workflow_dispatch:
    inputs:
      video_url:
        description: 'Direct Video URL (Leave blank to use auto-rotation)'
        required: false
        default: ''
      video_quality:
        description: 'Resolution [4K, 2K, 1080p, 720p]'
        required: true
        default: '2K'
      audio_url:
        description: 'Optional Audio URL (Leave blank if not needed)'
        required: false
        default: ''
      fb_key:
        description: 'Facebook Stream Key (Optional - Leave blank to use Secrets)'
        required: false
        default: ''
      yt_key:
        description: 'YouTube Stream Key (Optional - Leave blank to use Secrets)'
        required: false
        default: ''
      stream_mode:
        description: 'Platform [both, fb, yt]'
        required: true
        default: 'fb'
      loop_count:
        description: 'Loop [0=Once, 2=Twice, 10=10 Times, 24=24 Hours]'
        required: true
        default: '0'
      ratio:
        description: 'Crop Ratio [1=1:1, 2=4:5, 3=9:16, 4=3:4, 5=4:3]'
        required: true
        default: '1'
      filter:
        description: 'Filter [1=Pop, 2=Vivid, 3=Cyber, 4=Night, 5=Cinematic, 6=HDR]'
        required: true
        default: '1'
      speed:
        description: 'Speed [1=Normal, 2=1.05x, 3=1.10x, 4=1.25x, 5=1.5x, 6=0.8x]'
        required: true
        default: '1'
      fps:
        description: 'FPS [1=30, 2=60]'
        required: true
        default: '1'
      bitrate:
        description: 'Bitrate [8, 12, 16, 18] (Mbps)'
        required: true
        default: '12'
      gap_minutes:
        description: 'Gap before stream starts (Minutes)'
        required: true
        default: '1'

jobs:
  stream:
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - name: Checkout Code
        uses: actions/checkout@v4
        with:
          fetch-depth: 1
          token: ${{ secrets.GITHUB_TOKEN }}

      - name: Cache APT and Deno
        uses: actions/cache@v4
        with:
          path: |
            /var/cache/apt/archives
            /home/runner/.deno
          key: ${{ runner.os }}-apt-deno-v1
          restore-keys: |
            ${{ runner.os }}-apt-deno-
            ${{ runner.os }}-apt-

      - name: Setup Python & Cache Pip
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'
          cache: 'pip'

      - name: Install System Dependencies & Deno
        run: |
          set -euo pipefail
          sudo apt-get update -qq
          sudo apt-get install -y ffmpeg curl unzip python3-pip jq
          if ! command -v deno >/dev/null 2>&1; then
            curl -fsSL https://deno.land/install.sh | sh
          fi
          echo "$HOME/.deno/bin" >> "$GITHUB_PATH"
          export PATH="$HOME/.deno/bin:$PATH"
          deno --version || true

      - name: Install Python Dependencies
        run: |
          pip install -U "yt-dlp[default]" requests speedtest-cli

      - name: Prepare Deno Remote Rotation & Cookies
        id: deno_setup
        env:
          YOUTUBE_COOKIES: "${{ secrets.YOUTUBE_COOKIES }}"
        run: |
          set -euo pipefail
          REMOTES=("ejs:github" "ejs:npm")
          IDX=$((RANDOM % ${#REMOTES[@]}))
          PRIMARY="${REMOTES[$IDX]}"
          FALLBACK="${REMOTES[$((1 - IDX))]}"

          COOKIE_PATH=""
          if [ -n "${YOUTUBE_COOKIES:-}" ]; then
            COOKIE_PATH="$RUNNER_TEMP/youtube_cookies.txt"
            printf '%s\n' "$YOUTUBE_COOKIES" > "$COOKIE_PATH"
          fi

          {
            echo "primary=$PRIMARY"
            echo "fallback=$FALLBACK"
            echo "cookie_path=$COOKIE_PATH"
          } >> "$GITHUB_OUTPUT"

      - name: Run Master Streamer
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          PATH: "/home/runner/.deno/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

          # Secrets Fallback
          YOUTUBE_STREAM_KEY:  "${{ secrets.YOUTUBE_STREAM_KEY }}"
          FACEBOOK_STREAM_KEY: "${{ secrets.FACEBOOK_STREAM_KEY }}"

          # 🔥 Manual Keys (Inputs)
          MANUAL_FB_KEY: "${{ inputs.fb_key }}"
          MANUAL_YT_KEY: "${{ inputs.yt_key }}"

          # Deno Remote Rotation & Cookies
          DENO_REMOTE_COMPONENT:   "${{ steps.deno_setup.outputs.primary }}"
          DENO_FALLBACK_COMPONENT: "${{ steps.deno_setup.outputs.fallback }}"
          YOUTUBE_COOKIES_FILE:    "${{ steps.deno_setup.outputs.cookie_path }}"

          # Inputs Mapping
          MANUAL_VIDEO_URL: "${{ inputs.video_url }}"
          VIDEO_QUALITY:    "${{ inputs.video_quality }}"
          AUDIO_URL:        "${{ inputs.audio_url }}"

          STREAM_MODE:    "${{ inputs.stream_mode }}"
          LOOP_COUNT:     "${{ inputs.loop_count }}"
          RATIO:          "${{ inputs.ratio }}"
          FILTER:         "${{ inputs.filter }}"
          SPEED:          "${{ inputs.speed }}"
          FPS:            "${{ inputs.fps }}"
          BITRATE:        "${{ inputs.bitrate }}"
          STREAM_GAP_MIN: "${{ inputs.gap_minutes }}"
        run: python RTMP.py

      - name: Commit Streamed Links (Safe - No Videos)
        if: always()
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

          git add "*.txt" "*.json" "*.md" || true
          git add game_links_livestream/ game_links_streamed/ Manual_links/ gaming_runtime_v8/ || true
          git reset "*.mp4" || true

          git commit -m "🤖 Stream Complete [skip ci]" || echo "No changes to commit"
          git pull --rebase origin main || true
          git push || true
