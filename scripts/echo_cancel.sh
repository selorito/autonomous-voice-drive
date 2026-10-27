#!/usr/bin/env bash
# Istege bagli yanki engelleme (AEC): hoparlorden cikan vinc sesini mikrofondan cikarir -> vinc konusurken
# soylenen "dur" daha iyi duyulur. PulseAudio / PipeWire (pipewire-pulse) module-echo-cancel, webrtc yontemi.
# Ana cozum demo gunu kulaklik ya da yaka mikrofonu; bu ek bir katman. "dur" iceren vinc cumleleri calarken
# STOP'u yok sayma kurali (voice_crane.SELF_STOP_PHRASES) bundan bagimsiz olarak hep acik kalir.
#
#   ./scripts/echo_cancel.sh on       # modulu yukle, varsayilan mikrofon/hoparlor = yanki engellenmis cihazlar
#   ./scripts/echo_cancel.sh off      # modulu kaldir, eski varsayilanlara don
#   ./scripts/echo_cancel.sh status
set -e
STATE="${XDG_RUNTIME_DIR:-/tmp}/toros_echo_cancel"
SRC=toros_aec_source
SINK=toros_aec_sink

case "${1:-status}" in
  on)
    if pactl list short modules | grep -q "module-echo-cancel.*$SRC"; then
      echo "Yanki engelleme zaten acik."; exit 0
    fi
    pactl get-default-source > "$STATE.source"
    pactl get-default-sink > "$STATE.sink"
    pactl load-module module-echo-cancel aec_method=webrtc use_master_format=1 \
      source_name=$SRC sink_name=$SINK \
      source_master="$(cat "$STATE.source")" sink_master="$(cat "$STATE.sink")" > "$STATE.module"
    pactl set-default-source $SRC
    pactl set-default-sink $SINK
    echo "Yanki engelleme ACIK (modul $(cat "$STATE.module")). Kapatmak icin: $0 off"
    ;;
  off)
    if [ -f "$STATE.module" ]; then
      pactl unload-module "$(cat "$STATE.module")" 2>/dev/null || true
    fi
    for m in $(pactl list short modules | awk "/module-echo-cancel.*$SRC/ {print \$1}"); do
      pactl unload-module "$m"
    done
    [ -f "$STATE.source" ] && pactl set-default-source "$(cat "$STATE.source")" || true
    [ -f "$STATE.sink" ] && pactl set-default-sink "$(cat "$STATE.sink")" || true
    rm -f "$STATE.module" "$STATE.source" "$STATE.sink"
    echo "Yanki engelleme KAPALI, varsayilan cihazlar geri yuklendi."
    ;;
  status)
    if pactl list short modules | grep -q "module-echo-cancel.*$SRC"; then echo "acik"; else echo "kapali"; fi
    ;;
  *)
    echo "Kullanim: $0 on|off|status"; exit 1
    ;;
esac
