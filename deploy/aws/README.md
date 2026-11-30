# `deploy/aws`

CloudFormation + bootstrap + SSM helpers for a single Ubuntu 24.04 TreeFleet host.

See **[docs/DEPLOY-AWS.md](../../docs/DEPLOY-AWS.md)** for the ordered runbook.

## Deploy a branch (for example `feat/sentinel-handoff`)

The stack's `TreeFleetRepoRef` only matters on the first boot (user-data). To move an existing instance to
another branch, fetch it first, then re-run the fetched `bootstrap.sh` with that ref. The old script on disk
would otherwise re-check out the old branch.

Run these on the instance (SSM Session Manager or `send-command`; root for the second step):

```bash
sudo -u treefleet git -C /opt/treefleet fetch --depth 1 origin feat/sentinel-handoff
sudo -u treefleet git -C /opt/treefleet checkout -B feat/sentinel-handoff FETCH_HEAD
sudo TREEFLEET_REPO_REF=feat/sentinel-handoff PARAMETER_PREFIX=/treefleet \
  AWS_DEFAULT_REGION=ap-south-1 bash /opt/treefleet/deploy/aws/bootstrap.sh
```

Bootstrap is idempotent. It re-fetches the ref, rebuilds both venvs, re-renders `/etc/treefleet/treefleet.toml`
(including the `[pr]` table) and restarts `treefleet-ui`. Check the result with
`git -C /opt/treefleet rev-parse --abbrev-ref HEAD`, or from the laptop with
`demo-ready.ps1 -ExpectedBranch feat/sentinel-handoff`.

## The rendered `[pr]` table

`render-config.sh` (through `render_config.py`) writes `enabled = true`, `base = "main"`,
`repo = "AmartyaKumar11/pr-sentinel-demo"`, `trusted_commenters = ["AmartyaKumar11"]`, `watch = false` and
`auto_merge = false`. `repo` and `base` can be overridden with plain (non-secret) SSM String parameters
`/treefleet/PR_REPO` and `/treefleet/PR_BASE`, or with `TREEFLEET_PR_REPO` / `TREEFLEET_PR_BASE` in the
environment. Re-run bootstrap (or `render-config.sh` as root) after changing them.

## Idle watchdog and PR Sentinel

While the systemd unit `pr-sentinel.service` is active the watchdog does not power the box off for idleness.
The 12-hour uptime cap still applies, unless someone is connected to the UI.
