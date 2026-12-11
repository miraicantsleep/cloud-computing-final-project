#!/usr/bin/env bash
# Check vdc_meter.py with provider/pricing.json, then install it as the systemd service vdc-meter.
# usage: sudo provider/meter/install_meter.sh <the kit's vdc-portal folder>
set -eu

kit=$(realpath "${1:?usage: sudo $0 KIT_PORTAL_DIR}")
here=$(dirname "$(realpath "$0")")
config=$(dirname "$here")/pricing.json
env_file=/etc/vdc-meter.env

[ -f "$kit/vdc_meter.py" ] || { echo "no vdc_meter.py in $kit" >&2; exit 1; }
[ -n "${SUDO_USER:-}" ] || { echo "run it with sudo from the account the meter runs as" >&2; exit 1; }
if [ ! -f "$env_file" ]; then
    echo "create $env_file (chmod 600) with the meter's provider account first:" >&2
    echo "VDC_METER_USER=..." >&2
    echo "VDC_METER_PASSWORD=..." >&2
    exit 1
fi

# one round without saving first: what each metric would charge now
(
    set -a; . "$env_file"; set +a
    sudo -u "$SUDO_USER" --preserve-env=VDC_METER_USER,VDC_METER_PASSWORD VDC_METER_DIR="$here" \
        python3 "$kit/vdc_meter.py" --config "$config" --check
)

cat > /etc/systemd/system/vdc-meter.service <<UNIT
[Unit]
Description=vdc-meter: additional billing metrics
After=network-online.target
Wants=network-online.target

[Service]
User=$SUDO_USER
EnvironmentFile=$env_file
Environment=VDC_METER_DIR=$here
StateDirectory=vdc-meter
ExecStart=/usr/bin/python3 $kit/vdc_meter.py --config $config
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now vdc-meter
systemctl --no-pager status vdc-meter | head -5
