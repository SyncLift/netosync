# NetBox + OctoDNS Custom Script Sandbox

A standalone testbed for running a NetBox Custom Script ([scripts/octodns_sync.py](scripts/octodns_sync.py)) that wraps `octodns.manager.Manager` in Python—without needing a NetBox server or live DNS provider credentials.

## How It Maps to Your CLI Workflow

| CLI (`octodns-sync`) | NetBox Custom Script (`OctoDNSSync`) |
| --- | --- |
| `--config-file ...` (run twice for `ns1` and `ns2`) | Loops over `config_files` via `Manager(config_file=path).sync(...)` |
| `--doit` omitted / included | `dry_run=not commit` (NetBox **Commit changes** checkbox) |
| `--quiet` | `root_logger` set to `WARNING`, `Plan` logger kept at `INFO` |
| Terminal `stderr`/`stdout` logs | `NetBoxLogHandler` forwards Python `logging` to `self.log_info` / `log_warning` / `log_failure`, and `plan_output_fh` captures plan output for the NetBox Output tab |

### Important Event Rule (Automation Hook) Detail

When you run a Custom Script from the NetBox UI, `data` contains your script's form fields (`config_files`, `quiet`). When NetBox triggers the same script from an **Event Rule**, `data` is the serialized NetBox object (for example an IP Address or DNS record dict) rather than the form fields, and `commit` is `True`. `OctoDNSSync.run()` checks for form keys with `.get(...)` and falls back to `DEFAULT_CONFIG_FILES` and `quiet=True` when triggered by an Event Rule.

## Alternate: `scripts/octodns_lite.py` (20 lines)

[`scripts/octodns_lite.py`](scripts/octodns_lite.py) is a stripped-down alternate to the full script: only the config-syncing core, in 20 lines instead of 169. It keeps the same `OctoDNSSync` class name, the same `DEFAULT_CONFIG_FILES`, the same editable `config_files` form field, and the same dry-run/commit behavior (`dry_run=not commit`), including the Event Rule fallback to the default configs when `data` has no `config_files` field. Everything else is removed:

| Aspect | `octodns_sync.py` (full) | `octodns_lite.py` (alternate) |
| --- | --- | --- |
| Logging | Forwards Python `logging` into the NetBox log panel (`log_info` / `log_warning` / `log_failure` / `log_debug`) via `NetBoxLogHandler` | None — no handler is installed, so octoDNS log records go wherever the NetBox/RQ worker's default logging sends them |
| `quiet` toggle | `quiet` form field mirrors `octodns-sync --quiet` (root logger at `WARNING`, `Plan` logger at `INFO`) | No `quiet` field; logger levels are left untouched |
| Plan output | Captured via `plan_output_fh` and returned, so the plan appears in the NetBox Output tab | Not captured; the script returns only a per-config applied-change count (always `0` on a dry-run, since `Manager.sync()` counts applied changes), and the plan goes to stdout |
| Missing config file | Pre-checked with `Path.is_file()`, logged as a failure, remaining configs still run | No pre-check; `Manager` raises immediately and remaining configs are not attempted |
| Sync failure in one config | Caught, logged with traceback, remaining configs still run, then all failures are raised together as one `RuntimeError` | The exception propagates at once; remaining configs are not attempted |
| Config list parsing | Accepts a newline-separated string or a list/tuple of paths | Newline-separated string only (what the `TextVar` form field provides) |

Use the full version when you want the plan and progress visible in the NetBox UI and want every config attempted even if one fails. Use the lite version when you want the smallest possible script to audit and deploy, and are fine reading octoDNS output from the worker logs — for example when an Event Rule triggers the sync and nobody is watching the Output tab anyway. Deploy either file the same way (see [Deploying to NetBox](#deploying-to-netbox)); they are alternatives, so copy only one of them into `SCRIPTS_ROOT`.

## Project Layout

- `scripts/octodns_sync.py` — Pure NetBox Custom Script (only imports `extras.scripts`, `octodns.manager.Manager`, and Python stdlib). Ready to copy into NetBox.
- `scripts/octodns_lite.py` — 20-line alternate with only the config-syncing core: no logging, no `quiet` toggle, no plan capture (see [Alternate: `scripts/octodns_lite.py`](#alternate-scriptsoctodns_litepy-20-lines)).
- `extras/scripts.py` — Lightweight local shim of NetBox's `extras.scripts` (`Script`, `TextVar`, `BooleanVar`, `self.log_*`) so `OctoDNSSync` runs locally.
- `octodns-config/sbci-ns1.yaml` & `octodns-config/sbci-ns2.yaml` — Two octoDNS configs mirroring your dual-nameserver setup using `YamlProvider` as both source and target.
- `zones/source/`, `zones/ns1/`, `zones/ns2/` — Sample `example.com.` zone files with intentional drift so you can observe real diffs and applies locally.
- `run_local.py` — Local test harness supporting dry-run, commit, verbose logging, and Event Rule payload simulation.

## Running Locally

From `/home/djehauti/.gemini/antigravity/scratch/netbox-octodns-sync`:

1. **Dry-run (default, safe — mirrors `octodns-sync` without `--doit`)**:
   ```bash
   .venv/bin/python run_local.py --verbose
   ```
   Shows the planned changes for `sbci-ns1.yaml` and `sbci-ns2.yaml` without modifying `zones/ns1/` or `zones/ns2/`.

2. **Commit changes (mirrors `octodns-sync --doit`)**:
   ```bash
   .venv/bin/python run_local.py --commit --verbose
   ```
   Applies the sync so `zones/ns1/example.com.yaml` and `zones/ns2/example.com.yaml` match `zones/source/example.com.yaml`.

3. **Simulate a NetBox Event Rule (automation hook) payload**:
   ```bash
   .venv/bin/python run_local.py --event-hook
   ```

4. **Compare directly against `octodns-sync` CLI**:
   ```bash
   .venv/bin/octodns-sync --config-file octodns-config/sbci-ns1.yaml --quiet
   ```

## Deploying to NetBox

1. Copy `scripts/octodns_sync.py` (or the lite alternate, `scripts/octodns_lite.py`) into your NetBox `SCRIPTS_ROOT` (for example `/opt/netbox/netbox/scripts/octodns_sync.py`), or upload it under **Customization > Scripts** in the NetBox UI.
2. Verify `DEFAULT_CONFIG_FILES` at the top of the script you copied matches your production paths (`/opt/netbox/octodns-config/sbci-ns1.yaml` and `/opt/netbox/octodns-config/sbci-ns2.yaml`).
3. Ensure the `netbox` / `netbox-rq` service user can read the YAML configs and write any required state/credentials.
4. Note for **NetBox v4.7+**: core `extras.scripts` is deprecated in favor of the dedicated NetBox Scripts plugin, though scripts inheriting `Script` follow the same pattern.
