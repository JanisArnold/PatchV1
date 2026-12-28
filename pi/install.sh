#!/usr/bin/env bash
# Turns a fresh Raspberry Pi OS Lite (64-bit) into PATCH's body. Safe to run
# again, for example after an update.
#
#   sudo pi/install.sh
#
# tools/deploy-pi.ps1 copies everything here from the PC and runs it. The whole
# way from an empty SD card is in docs/pi-setup.md.
#
# If the round display stays dark or has the wrong size, force its mode; the
# seller's page names the resolution:
#
#   sudo DISPLAY_MODE=480x480 pi/install.sh
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "run it with sudo"; exit 1; }
repo=$(cd "$(dirname "$0")/.." && pwd)

# Everything comes from apt: no virtual environment, nothing to compile.
apt-get update
apt-get install -y alsa-utils python3-aiohttp python3-gpiozero python3-lgpio \
  python3-pygame

# The first microphone, and the best guess for a speaker: something on USB, then
# the headphone jack, then HDMI.
devices() { LC_ALL=C "$1" -l 2>/dev/null | sed -nE \
  's/^card [0-9]+: ([^ ]+) .*, device ([0-9]+):.*/plughw:CARD=\1,DEV=\2/p'; }
find_mic() { devices arecord | head -n 1; }
find_speaker() {
  { devices aplay | grep -viE 'hdmi|headphones'
    devices aplay | grep -i headphones
    devices aplay; } | head -n 1
}

# Writes KEY="value" into pi.env; the value may contain anything.
configure() {
  local value=${2//\\/\\\\}
  value=${value//\"/\\\"}
  grep -v "^$1=" /etc/patch/pi.env > /etc/patch/pi.env.new || true
  printf '%s="%s"\n' "$1" "$value" >> /etc/patch/pi.env.new
  install -m 600 /etc/patch/pi.env.new /etc/patch/pi.env
  rm /etc/patch/pi.env.new
}

# Cheap USB sound devices start almost silent.
turn_up() {
  local card=${1#*CARD=} control
  card=${card%%,*}
  LC_ALL=C amixer -c "$card" scontrols 2>/dev/null \
    | sed -nE "s/.*'(.*)',([0-9]+)$/\1,\2/p" | while read -r control; do
      amixer -q -c "$card" sset "$control" 85% "$2" 2>/dev/null || true
    done
}

id patch >/dev/null 2>&1 || useradd --system --create-home patch
usermod -aG audio,video,render,input,gpio patch

install -d /opt/patch/pi /opt/patch/core
install -m 644 "$repo"/pi/*.py /opt/patch/pi/
install -m 755 "$repo"/pi/check-sound.sh /opt/patch/
# The wire format is the only thing the two sides share.
install -m 644 "$repo"/core/__init__.py "$repo"/core/protocol.py /opt/patch/core/

install -d /etc/patch
if [ ! -f /etc/patch/pi.env ]; then
  install -m 600 "$repo"/pi/pi.env.example /etc/patch/pi.env
  set_up=1
fi

if [ -n "${DISPLAY_MODE:-}" ]; then
  # The D switches the output on even if the cheap HDMI board does not
  # announce itself.
  cmdline=/boot/firmware/cmdline.txt
  cp -n "$cmdline" "$cmdline.before-patch"
  sed -i -E 's/ ?video=HDMI-A-1:[^ ]*//' "$cmdline"
  sed -i "1 s/\$/ video=HDMI-A-1:${DISPLAY_MODE}@60D/" "$cmdline"
  echo "display mode set to ${DISPLAY_MODE}; it applies after a reboot"
fi

# The display belongs to the eye: no login prompt on it, and from the next
# start on no boot messages either. SSH is not affected.
systemctl disable --now getty@tty1.service 2>/dev/null || true
cmdline=/boot/firmware/cmdline.txt
if [ -f "$cmdline" ] && ! grep -q 'vt.global_cursor_default=0' "$cmdline"; then
  cp -n "$cmdline" "$cmdline.before-patch"
  sed -i -E '1 s/console=tty1/console=tty3/; 1 s/$/ quiet loglevel=3 logo.nologo vt.global_cursor_default=0/' "$cmdline"
fi

# "Hey PATCH, shut down": the service may do these two things as root, no more.
sudoers=$(mktemp)
echo 'patch ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot' > "$sudoers"
visudo -cqf "$sudoers" && install -m 440 "$sudoers" /etc/sudoers.d/patch
rm -f "$sudoers"

install -m 644 "$repo"/pi/patch-pi.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable patch-pi

if [ -n "${set_up:-}" ]; then
  mic=$(find_mic || true) speaker=$(find_speaker || true)
  [ -z "$mic" ] || { configure PATCH_MIC "$mic"; turn_up "$mic" cap; }
  [ -z "$speaker" ] || { configure PATCH_SPEAKER "$speaker"; turn_up "$speaker" unmute; }
  alsactl store 2>/dev/null || true
  echo
  echo "microphone: ${mic:-none found; plug it in, then see docs/pi-setup.md}"
  echo "speaker:    ${speaker:-none found; see docs/pi-setup.md}"
  if [ -t 0 ]; then
    read -rp "Address of the NAS, e.g. 192.168.1.20: " nas
    read -rsp "PATCH's password (PATCH_TOKEN on the NAS), not shown: " token
    echo
    configure PATCH_URL "ws://$nas:8765/ws"
    configure PATCH_TOKEN "$token"
  else
    echo "Now fill in PATCH_URL and PATCH_TOKEN in /etc/patch/pi.env."
  fi
fi

systemctl restart patch-pi
echo "PATCH is running. Follow it with: journalctl -fu patch-pi"
