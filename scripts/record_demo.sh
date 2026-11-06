#!/usr/bin/env bash
# Yedek demo videosu: tum ekran (Gazebo + kamera penceresi + terminaller) + mikrofon sesi + bilgisayarin sesi.
# Sunumda bir sey bozulursa bu video oynatilir.
#
#   ./scripts/record_demo.sh                 # demo_YYYYmmdd_HHMMSS.mp4, durdurmak icin: q (ya da Ctrl+C)
#   ./scripts/record_demo.sh cikti.mp4
# Gerekli: ffmpeg (sudo apt install ffmpeg), X11 oturumu (Wayland'de x11grab calismaz).
set -e
OUT="${1:-demo_$(date +%Y%m%d_%H%M%S).mp4}"
command -v ffmpeg >/dev/null || { echo "ffmpeg yok: sudo apt install ffmpeg"; exit 1; }
[ "${XDG_SESSION_TYPE:-x11}" = "wayland" ] && { echo "Wayland oturumu: x11grab calismaz, Xorg ile giris yap"; exit 1; }

SIZE=$(xdpyinfo 2>/dev/null | awk '/dimensions:/ {print $2}')
SIZE=${SIZE:-1920x1080}
MIC=$(pactl get-default-source)
SPK="$(pactl get-default-sink).monitor"        # vincin sesi (hoparlore giden)
echo "Kayit: $OUT  ($SIZE, mikrofon: $MIC, hoparlor: $SPK)  -- durdurmak icin q"

ffmpeg -hide_banner -loglevel warning \
  -video_size "$SIZE" -framerate 30 -f x11grab -i "${DISPLAY:-:0}" \
  -f pulse -i "$MIC" -f pulse -i "$SPK" \
  -filter_complex "[1:a][2:a]amix=inputs=2:duration=longest[a]" -map 0:v -map "[a]" \
  -c:v libx264 -preset veryfast -crf 23 -pix_fmt yuv420p -c:a aac -b:a 128k "$OUT"
echo "Kaydedildi: $OUT"
