#!/usr/bin/env bash
# Set up the GitHub Actions self-hosted runner on <campus-pc> (outside the cluster).
#
# Usage:
#   REPO_URL=https://github.com/<owner>/<repo> \
#   RUNNER_TOKEN=<short-lived-registration-token> \
#   IAC_LAB_SRC=/path/to/cloud2023/iac-lab \
#   ./paas/runner/setup_runner.sh
#
# Obtain a short-lived registration token from GitHub:
#   gh api -X POST repos/<owner>/<repo>/actions/runners/registration-token --jq .token

set -euo pipefail

: "${REPO_URL:?set REPO_URL (e.g. https://github.com/owner/repo)}"
: "${RUNNER_TOKEN:?set RUNNER_TOKEN from GitHub Actions runner settings or gh api}"

RUNNER_DIR="${RUNNER_DIR:-$HOME/actions-runner}"
RUNNER_NAME="${RUNNER_NAME:-$(hostname)}"
RUNNER_LABELS="${RUNNER_LABELS:-vdc}"
RUNNER_USER="${RUNNER_USER:-$(id -un)}"
IAC_LAB_DST="${IAC_LAB_DST:-/opt/cloud2023/iac-lab}"

echo "==> 1/5 Installing prerequisite packages (Docker, Ansible, Python, curl)"
# install only what is missing; an apt failure (e.g. an unrelated broken package on a rolling
# distribution) is not fatal as long as the tools end up present
need=()
for c in curl git python3 docker; do command -v "$c" >/dev/null || need+=("$c"); done
[ "${#need[@]}" -eq 0 ] || { sudo apt-get update -qq || true; sudo apt-get install -y -qq "${need[@]/docker/docker.io}" || true; }
python3 -c "import yaml, requests" 2>/dev/null || sudo apt-get install -y -qq python3-yaml python3-requests || true
# ansible-core: the distribution's when it installs cleanly, else a venv (/opt/vdc-ci) linked into /usr/local/bin
if ! command -v ansible-playbook >/dev/null && ! sudo apt-get install -y -qq ansible-core 2>/dev/null; then
  sudo python3 -m venv /opt/vdc-ci
  sudo /opt/vdc-ci/bin/pip install -q ansible-core pyyaml requests
  for b in ansible ansible-playbook ansible-galaxy; do sudo ln -sf /opt/vdc-ci/bin/$b /usr/local/bin/$b; done
fi
for c in curl git python3 docker ansible-playbook; do command -v "$c" >/dev/null || { echo "missing: $c" >&2; exit 1; }; done
python3 -c "import yaml, requests" || { echo "missing: python3 yaml/requests" >&2; exit 1; }
sudo usermod -aG docker "$RUNNER_USER"
# the autoscaler compares router log times with this PC's clock: keep it in sync
sudo timedatectl set-ntp true 2>/dev/null || echo "warning: enable time sync on this PC (NTP)" >&2

echo "==> 2/5 Installing Ansible collections"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ansible-galaxy collection install -r "$SCRIPT_DIR/../iac/requirements.yml"

echo "==> 3/5 Installing iac-lab tools at $IAC_LAB_DST"
if [ -n "${IAC_LAB_SRC:-}" ] && [ -d "$IAC_LAB_SRC" ]; then
  sudo mkdir -p "$(dirname "$IAC_LAB_DST")"
  sudo cp -r "$IAC_LAB_SRC" "$IAC_LAB_DST"
  sudo chown -R "$RUNNER_USER:$RUNNER_USER" "$(dirname "$IAC_LAB_DST")"
elif [ ! -f "$IAC_LAB_DST/vdc.py" ]; then
  echo "Warning: $IAC_LAB_DST/vdc.py not present; copy cloud2023/iac-lab there or set IAC_LAB_SRC" >&2
fi

echo "==> 4/5 Downloading and configuring GitHub Actions runner in $RUNNER_DIR"
mkdir -p "$RUNNER_DIR"
cd "$RUNNER_DIR"
if [ ! -f ./config.sh ]; then
  VER="$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest \
    | python3 -c "import sys,json; print(json.load(sys.stdin)['tag_name'].lstrip('v'))")"
  curl -fsSL -o "actions-runner-linux-x64-${VER}.tar.gz" \
    "https://github.com/actions/runner/releases/download/v${VER}/actions-runner-linux-x64-${VER}.tar.gz"
  tar xzf "actions-runner-linux-x64-${VER}.tar.gz"
  rm -f "actions-runner-linux-x64-${VER}.tar.gz"
fi

./config.sh --unattended \
  --url "$REPO_URL" \
  --token "$RUNNER_TOKEN" \
  --name "$RUNNER_NAME" \
  --labels "$RUNNER_LABELS" \
  --work "_work" \
  --replace

echo "==> 5/5 Installing and starting systemd service"
sudo ./svc.sh install "$RUNNER_USER"
sudo ./svc.sh start
sudo ./svc.sh status
