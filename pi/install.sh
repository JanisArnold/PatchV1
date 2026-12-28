#!/usr/bin/env bash
# Turns a fresh Raspberry Pi OS Lite (64-bit) into PATCH's body. Safe to run
# again, for example after an update.
#
#   sudo pi/install.sh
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

id patch >/dev/null 2>&1 || useradd --system --create-home patch
usermod -aG audio,video,render,input,gpio patch

install -d /opt/patch/pi /opt/patch/core
install -m 644 "$repo"/pi/*.py /opt/patch/pi/
# The wire format is the only thing the two sides share.
install -m 644 "$repo"/core/__init__.py "$repo"/core/protocol.py /opt/patch/core/

install -d /etc/patch
if [ ! -f /etc/patch/pi.env ]; then
  install -m 600 "$repo"/pi/pi.env.example /etc/patch/pi.env
  new_config=1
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

install -m 644 "$repo"/pi/patch-pi.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable patch-pi

if [ -n "${new_config:-}" ]; then
  echo
  echo "Now fill in /etc/patch/pi.env, then: sudo systemctl restart patch-pi"
  echo "Sound devices:"
  arecord -l || true
  aplay -l || true
else
  systemctl restart patch-pi
  echo "updated; follow it with: journalctl -fu patch-pi"
fi
