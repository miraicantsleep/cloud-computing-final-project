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
sudo apt-get update -qq
sudo apt-get install -y -qq curl git docker.io ansible-core python3 python3-yaml python3-requests
sudo usermod -aG docker "$RUNNER_USER"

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
