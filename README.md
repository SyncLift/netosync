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

## Project Layout

- `scripts/octodns_sync.py` — Pure NetBox Custom Script (only imports `extras.scripts`, `octodns.manager.Manager`, and Python stdlib). Ready to copy into NetBox.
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

1. Copy `scripts/octodns_sync.py` into your NetBox `SCRIPTS_ROOT` (for example `/opt/netbox/netbox/scripts/octodns_sync.py`), or upload it under **Customization > Scripts** in the NetBox UI.
2. Verify `DEFAULT_CONFIG_FILES` at the top of `scripts/octodns_sync.py` matches your production paths (`/opt/netbox/octodns-config/sbci-ns1.yaml` and `/opt/netbox/octodns-config/sbci-ns2.yaml`).
3. Ensure the `netbox` / `netbox-rq` service user can read the YAML configs and write any required state/credentials.
4. Note for **NetBox v4.7+**: core `extras.scripts` is deprecated in favor of the dedicated NetBox Scripts plugin, though scripts inheriting `Script` follow the same pattern.
