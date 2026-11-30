#!/usr/bin/env bash
# Patch /etc/treefleet/treefleet.toml for the EC2 layout.
# Relative orchestrator_venv / worker_venv join under the toml directory
# (config.py resolve_venv_root); with TREEFLEET_CONFIG=/etc/treefleet/treefleet.toml
# that wrongly becomes /etc/treefleet/.venv-*. Absolute paths under /opt/treefleet win.
set -euo pipefail

OPT_ROOT="${TREEFLEET_OPT_ROOT:-/opt/treefleet}"
WT_ROOT="${TREEFLEET_WT_ROOT:-/var/lib/treefleet/wt}"
OUT="${TREEFLEET_CONFIG:-/etc/treefleet/treefleet.toml}"
PREFIX="${PARAMETER_PREFIX:-/treefleet}"
PREFIX="${PREFIX%/}"

# Plain (non-secret) SSM String parameters may override the target repo and base. Env wins, then SSM, then the default.
ssm_plain() {
  command -v aws >/dev/null 2>&1 || return 0
  local val
  val="$(aws ssm get-parameter --name "${PREFIX}/$1" --query Parameter.Value --output text 2>/dev/null || true)"
  if [[ "$val" != "None" ]]; then printf '%s' "$val"; fi
}
PR_REPO="${TREEFLEET_PR_REPO:-$(ssm_plain PR_REPO)}"
PR_REPO="${PR_REPO:-AmartyaKumar11/pr-sentinel-demo}"
PR_BASE="${TREEFLEET_PR_BASE:-$(ssm_plain PR_BASE)}"
PR_BASE="${PR_BASE:-main}"
PR_TRUSTED="${TREEFLEET_PR_TRUSTED:-AmartyaKumar11}"

install -d -m 0755 "$(dirname "$OUT")"

if [[ -f "${OPT_ROOT}/treefleet.toml" ]]; then
  cp "${OPT_ROOT}/treefleet.toml" "$OUT"
elif [[ -f "${OPT_ROOT}/treefleet.toml.example" ]]; then
  cp "${OPT_ROOT}/treefleet.toml.example" "$OUT"
elif [[ ! -f "$OUT" ]]; then
  printf '[paths]\nworktree_other = "%s"\n' "$WT_ROOT" >"$OUT"
fi

python3 "$(dirname "$0")/render_config.py" "$OUT" "$OPT_ROOT" "$WT_ROOT" "$PR_REPO" "$PR_BASE" "$PR_TRUSTED"

chown treefleet:treefleet "$OUT" 2>/dev/null || true
chmod 0644 "$OUT"
