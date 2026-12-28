# Setting up the Raspberry Pi

From an empty SD card to a PATCH that listens. Written for a Pi 4 with a USB
microphone. Everything can lie open on the table; the housing comes later.

## 1. Write the SD card

1. Install [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on the
   PC and put the SD card in. **Everything on the card will be erased.**
2. Device: **Raspberry Pi 4**. System: **Raspberry Pi OS (other) > Raspberry Pi
   OS Lite (64-bit)**. Storage: the SD card.
3. Let it edit the settings before writing:
   - hostname `patch`
   - a user name and a password of your own
   - your Wi-Fi name, password and country
   - time zone Europe/Zurich
   - **SSH: on**, with a public key if you have one. On this PC it is in
     `C:\Users\<you>\.ssh\id_ed25519.pub`; open it in the editor and copy the
     whole line. With a password it works too.

## 2. Connect

With the power **off**:

| Part | Where |
|---|---|
| SD card | slot underneath |
| USB microphone | any USB port |
| Speaker | USB, or the round headphone socket. A bare loudspeaker does not work there; it needs an amplifier |
| Display | the micro-HDMI port **next to the USB-C socket**, plus its own power cable, often USB |
| Power | USB-C, last. Use a 5 V / 3 A supply; a phone charger may be too weak |

The first start takes about two minutes. Then, on the PC:

```
ssh <user>@patch.local
```

If the name is not found, look up the Pi's address in your router and use that.
`exit` brings you back.

## 3. Install PATCH

On the PC, in the project folder:

```
powershell -ExecutionPolicy Bypass -File tools\deploy-pi.ps1 -Pi <user>@patch.local
```

It copies the program, installs what it needs, finds the microphone and the
speaker, and asks for the NAS's address and PATCH's password. PATCH then starts
by itself, also after every power cut. The same command installs updates later.

## 4. Check

```
ssh -t <user>@patch.local sudo /opt/patch/check-sound.sh
```

records four seconds and plays them back. Then say **"Hey PATCH, how are you?"**

Only one device can be connected to PATCH at a time, so close the dev client on
the PC first.

## If something does not work

| Problem | Try |
|---|---|
| Nothing happens | `ssh <user>@patch.local journalctl -u patch-pi -n 30` and read the last lines |
| "refused the connection" | the password is wrong: `sudo nano /etc/patch/pi.env`, then `sudo systemctl restart patch-pi` |
| Too quiet, or no sound | `alsamixer`: F6 picks the device, the arrow keys the volume |
| Wrong microphone or speaker | `arecord -l` and `aplay -l` list them. Write `plughw:CARD=<name>,DEV=0` into `/etc/patch/pi.env` |
| Display dark or wrong size | install again with its resolution, then reboot: `... deploy-pi.ps1 -Pi <user>@patch.local -DisplayMode 480x480` |
| No display yet | nothing to do; PATCH works without |

## Switching off and on

PATCH starts by itself when the Pi gets power. Before unplugging it, shut it
down, because cutting the power can damage the SD card. Say **"Hey PATCH, shut
down"**, or from the PC:

```
ssh -t <user>@patch.local sudo poweroff
```

The NAS containers also come back after a NAS restart, unless the project was
stopped by hand in the Container Manager before.

**Status, 2026-12-28: works on a Pi 4** with a USB microphone and the 2.1" round
480x480 display.
