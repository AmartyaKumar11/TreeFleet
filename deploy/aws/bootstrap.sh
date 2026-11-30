#!/usr/bin/env bash
# Idempotent first-boot / re-bootstrap for TreeFleet on Ubuntu 24.04.
# Never echoes secret values. Logs to /var/log/treefleet-bootstrap.log.
#
# Design: root installs packages and systemd units; repo / venv / cursor-agent
# work runs as user treefleet so ownership stays consistent across re-runs.
#
# Cloud-init user-data often runs as root with HOME unset; set defaults BEFORE set -u.
export HOME="${HOME:-/root}"
export PATH="/root/.local/bin:/home/treefleet/.local/bin:/usr/local/bin:/snap/bin:/usr/bin:/bin${PATH:+:$PATH}"
export DEBIAN_FRONTEND="${DEBIAN_FRONTEND:-noninteractive}"

set -euo pipefail

LOG=/var/log/treefleet-bootstrap.log
exec > >(tee -a "$LOG") 2>&1

as_treefleet() {
  # Always give the service user a real HOME and PATH (sudo -H alone is not enough under set -u).
  sudo -u treefleet -H env HOME=/home/treefleet \
    PATH="/home/treefleet/.local/bin:/usr/local/bin:/usr/bin:/bin" \
    "$@"
}

if [[ -z "${AWS_DEFAULT_REGION:-}" ]]; then
  _tok="$(curl -fsS -m 2 -X PUT "http://169.254.169.254/latest/api/token" \
    -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true)"
  if [[ -n "${_tok}" ]]; then
    AWS_DEFAULT_REGION="$(curl -fsS -m 2 -H "X-aws-ec2-metadata-token: ${_tok}" \
      http://169.254.169.254/latest/meta-data/placement/region 2>/dev/null || true)"
  fi
  unset _tok
fi
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-}"

# Last-resort defaults match the CloudFormation template (public repos).
: "${TREEFLEET_REPO_URL:=https://github.com/AmartyaKumar11/TreeFleet.git}"
: "${TREEFLEET_REPO_REF:=main}"
: "${TARGET_REPO_URL:=https://github.com/AmartyaKumar11/pr-sentinel-demo}"
: "${PARAMETER_PREFIX:=/treefleet}"
: "${IDLE_MINUTES:=45}"
: "${MAX_UPTIME_HOURS:=12}"

PREFIX="${PARAMETER_PREFIX%/}"

echo "==> apt packages"
apt-get update -y
apt-get install -y \
  git curl ca-certificates build-essential \
  python3.12 python3.12-venv python3-pip \
  unzip jq

echo "==> GitHub CLI"
if ! command -v gh >/dev/null 2>&1; then
  curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg status=none
  chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
    > /etc/apt/sources.list.d/github-cli.list
  apt-get update -y
  apt-get install -y gh
fi

echo "==> AWS CLI v2 (snap)"
if ! command -v aws >/dev/null 2>&1; then
  snap install aws-cli --classic
fi
export PATH="/snap/bin:${PATH}"

echo "==> user and directories"
id treefleet >/dev/null 2>&1 || useradd --system --create-home --shell /bin/bash treefleet
install -d -o treefleet -g treefleet -m 0755 \
  /opt/treefleet \
  /var/lib/treefleet \
  /var/lib/treefleet/repo \
  /var/lib/treefleet/runs \
  /var/lib/treefleet/wt \
  /etc/treefleet \
  /home/treefleet/.local/bin

# Prefer URLs from existing checkouts when user-data env is missing (re-run).
if [[ -d /opt/treefleet/.git ]]; then
  _u="$(as_treefleet git -C /opt/treefleet remote get-url origin 2>/dev/null || true)"
  if [[ -n "${_u}" ]]; then TREEFLEET_REPO_URL="${_u}"; fi
  unset _u
fi
if [[ -d /var/lib/treefleet/repo/.git ]]; then
  _u="$(as_treefleet git -C /var/lib/treefleet/repo remote get-url origin 2>/dev/null || true)"
  if [[ -n "${_u}" ]]; then TARGET_REPO_URL="${_u}"; fi
  unset _u
fi

echo "==> TreeFleet source at /opt/treefleet (as treefleet)"
# Ensure ownership before any git as treefleet (repairs root-owned leftovers).
chown -R treefleet:treefleet /opt/treefleet
if [[ ! -d /opt/treefleet/.git ]]; then
  # Clone into an empty owned dir: git refuses non-empty targets, so use a temp then move.
  as_treefleet bash -lc "
    set -euo pipefail
    tmp=\$(mktemp -d /tmp/treefleet-src.XXXXXX)
    git clone --depth 1 --branch '${TREEFLEET_REPO_REF}' '${TREEFLEET_REPO_URL}' \"\$tmp/src\"
    shopt -s dotglob
    mv \"\$tmp/src\"/* /opt/treefleet/
    rmdir \"\$tmp/src\" \"\$tmp\"
  "
else
  as_treefleet bash -lc "
    set -euo pipefail
    cd /opt/treefleet
    git remote set-url origin '${TREEFLEET_REPO_URL}' || true
    git fetch --depth 1 origin '${TREEFLEET_REPO_REF}' || git fetch --depth 1 origin
    git checkout -B '${TREEFLEET_REPO_REF}' FETCH_HEAD 2>/dev/null \
      || git checkout -B '${TREEFLEET_REPO_REF}' 'origin/${TREEFLEET_REPO_REF}'
  "
fi
chown -R treefleet:treefleet /opt/treefleet

echo "==> target repo at /var/lib/treefleet/repo (as treefleet)"
GH_TOKEN=""
if command -v aws >/dev/null 2>&1 && [[ -n "${AWS_DEFAULT_REGION}" ]]; then
  GH_TOKEN="$(aws ssm get-parameter --name "${PREFIX}/GH_TOKEN" --with-decryption --query Parameter.Value --output text 2>/dev/null || true)"
  if [[ "$GH_TOKEN" == "None" ]]; then GH_TOKEN=""; fi
fi
clone_url="$TARGET_REPO_URL"
if [[ -n "$GH_TOKEN" ]]; then
  clone_url="$(python3 - "$TARGET_REPO_URL" "$GH_TOKEN" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit
url, token = sys.argv[1], sys.argv[2]
parts = urlsplit(url)
netloc = f"x-access-token:{token}@{parts.hostname}"
if parts.port:
    netloc += f":{parts.port}"
print(urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)))
PY
)"
fi
chown -R treefleet:treefleet /var/lib/treefleet/repo
if [[ ! -d /var/lib/treefleet/repo/.git ]]; then
  as_treefleet git clone --depth 1 "$clone_url" /var/lib/treefleet/repo
else
  as_treefleet git -C /var/lib/treefleet/repo remote set-url origin "$TARGET_REPO_URL" || true
  as_treefleet git -C /var/lib/treefleet/repo fetch --depth 1 origin || true
  # Keep the local default branch current so nothing branches from an old copy. Fast-forward only; say so if it cannot.
  default_branch="$(as_treefleet git -C /var/lib/treefleet/repo symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null | sed 's#^origin/##' || true)"
  default_branch="${default_branch:-main}"
  if as_treefleet git -C /var/lib/treefleet/repo rev-parse --verify --quiet "refs/remotes/origin/${default_branch}" >/dev/null; then
    if [[ "$(as_treefleet git -C /var/lib/treefleet/repo rev-parse --abbrev-ref HEAD)" == "${default_branch}" ]]; then
      if as_treefleet git -C /var/lib/treefleet/repo merge --ff-only "origin/${default_branch}" >/dev/null 2>&1; then
        echo "==> fast-forwarded ${default_branch} to origin/${default_branch}"
      else
        echo "WARNING: could not fast-forward ${default_branch} to origin/${default_branch} (local changes or diverged history); runs still branch from origin/${default_branch}" >&2
      fi
    elif as_treefleet git -C /var/lib/treefleet/repo fetch origin "${default_branch}:${default_branch}" >/dev/null 2>&1; then
      echo "==> fast-forwarded ${default_branch} to origin/${default_branch}"
    else
      echo "WARNING: could not fast-forward ${default_branch} to origin/${default_branch}; runs still branch from origin/${default_branch}" >&2
    fi
  else
    echo "WARNING: origin/${default_branch} is not available; local ${default_branch} was not updated" >&2
  fi
fi
unset GH_TOKEN clone_url
chown -R treefleet:treefleet /var/lib/treefleet/repo

echo "==> uv + Python venvs as treefleet (always --clear, always reinstall)"
# Intentional single quotes: expand HOME/PATH inside the treefleet user shell.
# shellcheck disable=SC2016
as_treefleet bash -lc '
  set -euo pipefail
  export HOME=/home/treefleet
  export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    # shellcheck disable=SC1091
    if [[ -f "$HOME/.local/bin/env" ]]; then source "$HOME/.local/bin/env"; fi
    export PATH="$HOME/.local/bin:$PATH"
  fi
  command -v uv >/dev/null 2>&1
  cd /opt/treefleet
  uv venv --clear .venv-orch
  uv pip install -p .venv-orch -e ".[orchestrator,dev]"
  uv venv --clear .venv-worker
  uv pip install -p .venv-worker -e ".[worker]"
  test -x /opt/treefleet/.venv-orch/bin/treefleet
'

echo "==> cursor-agent as treefleet (never root)"
# Supply-chain note: installer URL is https://cursor.com/install — pin/review before production.
# shellcheck disable=SC2016
as_treefleet bash -lc '
  set -euo pipefail
  export HOME=/home/treefleet
  export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
  if ! command -v cursor-agent >/dev/null 2>&1 && ! command -v agent >/dev/null 2>&1; then
    curl -fsS https://cursor.com/install | bash
  fi
  command -v cursor-agent >/dev/null 2>&1 || command -v agent >/dev/null 2>&1
'

echo "==> install helper scripts and systemd units"
install -d -m 0755 /usr/local/lib/treefleet
install -o root -g root -m 0755 /opt/treefleet/deploy/aws/render-env.sh /usr/local/lib/treefleet/render-env.sh
install -o root -g root -m 0755 /opt/treefleet/deploy/aws/render-config.sh /usr/local/lib/treefleet/render-config.sh
install -o root -g root -m 0644 /opt/treefleet/deploy/aws/render_config.py /usr/local/lib/treefleet/render_config.py
install -o root -g root -m 0755 /opt/treefleet/deploy/aws/setup-host.sh /usr/local/lib/treefleet/setup-host.sh
install -o root -g root -m 0755 /opt/treefleet/deploy/aws/idle-watch.sh /usr/local/lib/treefleet/idle-watch.sh
install -o root -g root -m 0644 /opt/treefleet/deploy/aws/idle_decide.py /usr/local/lib/treefleet/idle_decide.py
install -o root -g root -m 0755 /opt/treefleet/deploy/aws/smoke.sh /usr/local/bin/treefleet-smoke

echo "==> /etc/treefleet/treefleet.toml (absolute venv + worktree paths + [pr])"
/usr/local/lib/treefleet/render-config.sh

install -o root -g root -m 0644 /opt/treefleet/deploy/aws/treefleet-ui.service /etc/systemd/system/treefleet-ui.service
install -o root -g root -m 0644 /opt/treefleet/deploy/aws/treefleet-idle.service /etc/systemd/system/treefleet-idle.service
install -o root -g root -m 0644 /opt/treefleet/deploy/aws/treefleet-idle.timer /etc/systemd/system/treefleet-idle.timer

cat > /etc/treefleet/idle.env <<EOF
IDLE_MINUTES=${IDLE_MINUTES}
MAX_UPTIME_HOURS=${MAX_UPTIME_HOURS}
PARAMETER_PREFIX=${PREFIX}
EOF
chmod 0644 /etc/treefleet/idle.env

if [[ ! -f /etc/treefleet/env ]]; then
  umask 077
  touch /etc/treefleet/env
fi
chown treefleet:treefleet /etc/treefleet/env
chmod 0600 /etc/treefleet/env

echo "==> migrate runs/ out of the target repo (older units used repo as cwd)"
if [[ -d /var/lib/treefleet/repo/runs ]]; then
  mkdir -p /var/lib/treefleet/runs
  # Move contents; do not delete the target checkout itself.
  shopt -s dotglob nullglob
  for item in /var/lib/treefleet/repo/runs/*; do
    base="$(basename "$item")"
    if [[ -e "/var/lib/treefleet/runs/${base}" ]]; then
      continue
    fi
    mv "$item" /var/lib/treefleet/runs/
  done
  shopt -u dotglob nullglob
  rmdir /var/lib/treefleet/repo/runs 2>/dev/null || true
fi

echo "==> final ownership"
# ui.token is created by treefleet ui --token-file on first start (0600). Never truncate it.
chown -R treefleet:treefleet /opt/treefleet /var/lib/treefleet /home/treefleet
chown treefleet:treefleet /etc/treefleet/treefleet.toml /etc/treefleet/env
# Preserve mode if the token file already exists from a prior boot.
if [[ -f /var/lib/treefleet/ui.token ]]; then
  chmod 0600 /var/lib/treefleet/ui.token
  chown treefleet:treefleet /var/lib/treefleet/ui.token
fi

systemctl daemon-reload
systemctl enable treefleet-ui.service treefleet-idle.timer
# Render env before first start so missing SSM secrets get hosting placeholders.
PARAMETER_PREFIX="${PREFIX}" AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-}" \
  /usr/local/lib/treefleet/render-env.sh
echo "==> git identity + gh credential helper (treefleet user)"
/usr/local/lib/treefleet/setup-host.sh
systemctl restart treefleet-ui.service || systemctl start treefleet-ui.service
systemctl start treefleet-idle.timer
# Give the unit a moment to leave "activating"
sleep 3
systemctl is-active treefleet-ui.service
systemctl is-active treefleet-idle.timer

echo "==> bootstrap complete"
