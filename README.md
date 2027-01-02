# Pool claimer (Render worker)

Watches John Higgins's Salesforce pool and claims only top-tier fit accounts for Caitlin Willard
(PATCH Account.OwnerId, guarded by If-Unmodified-Since). Runs as one always-on Render Background Worker.

## Layout
- `claimer.py`: the worker (single foreground process; Render restarts it on crash)
- `sfapi.py`: Salesforce REST client; never logs token values
- `fitgate.py`, `test_fitgate.py`: ICP fit gate and its tests (`python3 test_fitgate.py`)
- `build_allowlist.py` + `sources/`: rebuilds the allowlist from the Core claim list snapshots
- `config.json`: caps, thresholds, poll speed (hot-reloaded; change via redeploy)
- `allowlist.csv`: seed copied to the disk on first boot; `allowlist_overrides.csv` is read from the repo on every rebuild
- `new-finance-feed.csv`: merged into the disk feed on every start (union by account_id). Add rows with `/workspace/pool-claimer-render-ops/push_feed.sh` (commit, push, deploy)
- `render_status.sh`: latest deploy, HEARTBEAT and claim/error lines via the Render API

## Environment
| Var | Required | Purpose |
| --- | --- | --- |
| `SF_TOKEN_JSON` | yes (or `SF_TOKEN_FILE`) | Salesforce token JSON (`access_token`, `refresh_token`, `instance_url`). Secret. |
| `SF_TOKEN_FILE` | alt | Path to the same JSON, e.g. a Render secret file at `/etc/secrets/sf_token.json` |
| `DATA_DIR` | no (default `/var/data`) | Persistent disk: state, claims, skipped, status, log, refreshed token |
| `STATUS_WEBHOOK_URL` | no | Every 5 min, POSTs status + last 50 claims + new skipped rows (JSON, no tokens) |
| `SNAPSHOT_EVERY_S` | no (300) | Snapshot interval |
| `DRY_RUN` | no | `1` = never claims (same as `--dry-run` or a `DATA_DIR/DRY_RUN` file) |

When the token is refreshed it is written to `DATA_DIR/sf_token.json` (mode 600). Re-uploading a different
`SF_TOKEN_JSON` takes precedence over the disk copy on the next start.

## Operating
- Pause without redeploying: Render Shell, `touch /var/data/STOP` (remove it to resume).
- Status: `/var/data/status.json`; every 5 minutes a `HEARTBEAT {...}` line is written to the Render log.
- Logs: Render log stream, plus `/var/data/claimer.log` (rotates at 20 MB; jsonl files at 50 MB).
- Run exactly one instance (the disk enforces this). Never run it alongside the old box claimer.

## Tests
`DATA_DIR=/tmp/x python3 test_fitgate.py && DATA_DIR=/tmp/x python3 test_merge_feed.py`

## Local test
```bash
DATA_DIR=/tmp/pc-test/data SF_TOKEN_FILE=/tmp/pc-test/token.json SF_DISABLE_REFRESH=1 python3 -u claimer.py --dry-run
```

## Claim rules (Jan 1, 2027)
An account in John Higgins's pool is auto-claimed when any one of these holds, subject to the guards below:
1. **Really good fit, new to the pool** (`fitgate.really_good_fit`): strong ICP (software, SaaS, AI, software-led or suitable financial services; 50+ employees known; no disqualifier), US/Canada/Australia HQ, not on NetSuite, not acquired, and 2+ fit markers (VC round Series A-E/Growth, Tiger/High priority, QuickBooks/Xero/spreadsheets, Stripe/Ramp/Brex/Chargebee, multi-entity, Clay ICP Qualified). Only for accounts that arrived (Owner_Last_Updated__c, else CreatedDate) after the fit-only path went live (`DATA_DIR/fit_path_since.json`, written once) and within 7 days; claimed at cooldown end.
2. **New finance leader** (CFO, VP Finance, Controller, Head of Finance) in the new-finance feed, on a strong-ICP account.
3. **Hiring for one of those roles** (feed title "Job post: ..."). Titles ending ", double points" (post mentions AI, ERP or an implementation) score double (50 / 40) and fire first; the feed merge and push_feed upgrade an existing row to double points.
Plus the 309-account allowlist at score 85+.

Guards: 40 claims/day; Strategic and Non Core never; Core only from 2027-01-04 00:00 PT (even if the pod lists it); UK/Ireland blocked; competitors, accounting firms, banks, insurers, lenders, public companies and duplicates another rep owns (same domain or exact name) are skipped. Company size is never a reason to skip.
