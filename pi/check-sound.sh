#!/usr/bin/env bash
# Records four seconds and plays them back, with the devices PATCH uses.
#
#   sudo /opt/patch/check-sound.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run it with sudo"; exit 1; }
set -a; . /etc/patch/pi.env; set +a
clip=$(mktemp --suffix=.wav)
trap 'rm -f "$clip"; systemctl start patch-pi' EXIT
systemctl stop patch-pi   # it holds the microphone

echo "microphone $PATCH_MIC: speak now, for four seconds"
arecord -q -D "$PATCH_MIC" -f S16_LE -c 1 -r 16000 -d 4 "$clip"
python3 - "$clip" <<'END'
import array, sys, wave
with wave.open(sys.argv[1]) as w:
    peak = max(map(abs, array.array("h", w.readframes(w.getnframes()))), default=0)
print(f"loudest moment: {peak * 100 // 32768} %",
      "- too quiet, turn it up with: alsamixer" if peak < 3000 else
      "- too loud, turn it down with: alsamixer" if peak > 32000 else "- good")
END
echo "speaker $PATCH_SPEAKER: you should hear yourself"
aplay -q -D "$PATCH_SPEAKER" "$clip"
