#!/bin/bash
# Install the Pi HID bridge on the Pi.
#
#   sudo ./install.sh                                   # asks for the API password
#   sudo ./install.sh --password-file FILE [--delete-password-file]
#   ./install.sh --check-only --password-file FILE      # only validate the password
#
# The API password is mandatory: at least 12 printable ASCII characters, no
# spaces at the ends. It is stored in /etc/pihid/password (root:pihid, 0640)
# and every client must send it.
set -euo pipefail
export LC_ALL=C   # byte-wise length and character classes for the password check

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

HERE="$(cd "$(dirname "$0")" && pwd)"
MIN_LEN=12

PASSWORD_FILE=""
DELETE_PASSWORD_FILE=0
CHECK_ONLY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --password-file) PASSWORD_FILE="${2:?--password-file needs a path}"; shift 2 ;;
        --delete-password-file) DELETE_PASSWORD_FILE=1; shift ;;
        --check-only) CHECK_ONLY=1; shift ;;
        -h|--help) usage ;;
        *) echo "unknown option: $1" >&2; usage 1 ;;
    esac
done
[ "$CHECK_ONLY" = 1 ] || [ "$(id -u)" -eq 0 ] || { echo "run with sudo: sudo ./install.sh" >&2; exit 1; }

# 0. The API password: from a file (unattended first boot) or asked for.
if [ -n "$PASSWORD_FILE" ]; then
    [ -f "$PASSWORD_FILE" ] || { echo "password file not found: $PASSWORD_FILE" >&2; exit 1; }
    PASSWORD="$(tr -d '\r\n' < "$PASSWORD_FILE")"
elif [ -t 0 ]; then
    read -r -s -p "API password (min $MIN_LEN characters): " PASSWORD; echo
    read -r -s -p "Repeat API password: " PASSWORD2; echo
    [ "$PASSWORD" = "$PASSWORD2" ] || { echo "passwords do not match" >&2; exit 1; }
else
    echo "an API password is required: use --password-file FILE or run in a terminal" >&2
    exit 1
fi
if [ "${#PASSWORD}" -lt "$MIN_LEN" ]; then
    echo "API password must be at least $MIN_LEN characters" >&2
    exit 1
fi
# It travels in an HTTP header: printable ASCII only (bytes 0x20-0x7E).
if [[ ! "$PASSWORD" =~ ^[\ -~]+$ ]]; then
    echo "API password must use printable ASCII characters only (no accents, emoji, tabs)" >&2
    exit 1
fi
if [[ "$PASSWORD" == " "* || "$PASSWORD" == *" " ]]; then
    echo "API password must not start or end with a space" >&2
    exit 1
fi
if [ "$CHECK_ONLY" = 1 ]; then
    echo "API password OK"
    exit 0
fi

CONFIG=/boot/firmware/config.txt
[ -f "$CONFIG" ] || CONFIG=/boot/config.txt

# 1. USB device (gadget) mode on the USB-C port.
NEED_REBOOT=0
if ! grep -q '^dtoverlay=dwc2' "$CONFIG"; then
    printf '\n[all]\ndtoverlay=dwc2,dr_mode=peripheral\n' >> "$CONFIG"
    echo "added dtoverlay=dwc2,dr_mode=peripheral to $CONFIG"
fi
for mod in dwc2 libcomposite; do
    grep -qx "$mod" /etc/modules || echo "$mod" >> /etc/modules
done
# The overlay only takes effect after a reboot; until then there is no UDC.
modprobe libcomposite 2>/dev/null || true
[ -n "$(ls -A /sys/class/udc 2>/dev/null)" ] || NEED_REBOOT=1

# 2. Service user and files.
id pihid >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin pihid
install -d -m 755 /opt/pihid
install -m 644 "$HERE"/keymap.py "$HERE"/hid.py "$HERE"/server.py /opt/pihid/
install -m 755 "$HERE"/gadget_setup.py /opt/pihid/

install -d -m 750 -o root -g pihid /etc/pihid
( umask 027; printf '%s\n' "$PASSWORD" > /etc/pihid/password )
chown root:pihid /etc/pihid/password
chmod 640 /etc/pihid/password
unset PASSWORD PASSWORD2
if [ "$DELETE_PASSWORD_FILE" = 1 ] && [ -n "$PASSWORD_FILE" ]; then
    rm -f "$PASSWORD_FILE"
fi

if [ ! -f /etc/pihid/env ]; then
    cat > /etc/pihid/env <<'EOF'
PIHID_PORT=8080
# Optional: only accept these client IPs/networks, e.g. 192.168.1.20/32
#PIHID_ALLOW=
EOF
fi

# 3. Let the pihid user write to /dev/hidg*.
cat > /etc/udev/rules.d/90-pihid.rules <<'EOF'
KERNEL=="hidg[0-9]*", GROUP="pihid", MODE="0660"
EOF
udevadm control --reload-rules

# 4. Services.
install -m 644 "$HERE"/pihid-gadget.service "$HERE"/pihid-server.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable pihid-gadget.service pihid-server.service

echo
echo "Installed. API password saved to /etc/pihid/password."
if [ "$NEED_REBOOT" = 1 ]; then
    echo "Reboot to turn on USB gadget mode:  sudo reboot"
else
    systemctl restart pihid-gadget.service pihid-server.service
    systemctl --no-pager status pihid-server.service | head -5 || true
fi
