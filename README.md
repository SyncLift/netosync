# NetBox + OctoDNS Custom Script Sandbox

A standalone testbed for running a NetBox Custom Script ([scripts/octodns_sync.py](scripts/octodns_sync.py)) that wraps `octodns.manager.Manager` in Python—without needing a NetBox server or live DNS provider credentials.

## How It Maps to Your CLI Workflow

| CLI (`octodns-sync`) | NetBox Custom Script (`OctoDNSSync`) |
| --- | --- |
| `--config-file ...` (run twice for `ns1` and `ns2`) | Loops over `config_files` via `Manager(config_file=path).sync(...)` |
| `--doit` omitted / included | `dry_run=not commit` (NetBox **Commit changes** checkbox) |
| `--quiet` | `quiet` form field: root logger at `WARNING` (plan captured separately) |
| `--debug` | `debug` form field: root logger at `DEBUG` (overrides `quiet`) |
| `--force` | `force` form field: apply plans over octoDNS safety thresholds (>30% updates/deletes, root NS changes). Without it, an unsafe plan is refused even on a dry-run |
| `--eligible-zones/-sources/-targets`, `--checksum` | Matching form fields (comma/newline lists; the scripts compute plan checksums on dry-runs and verify them on checksum commits whether or not the config sets `enable_checksum` (leave it unset in configs the Event Rule commits unchecked -- with it set, octoDNS refuses a commit carrying no checksum); the dry-run output includes one `checksum=...` per config to copy, a commit supplies one checksum per config file in order (comma/newline separated, count must match or nothing applies), and a checksum submitted without Commit is refused (octoDNS would otherwise apply)) |
| Terminal `stderr`/`stdout` logs | `NetBoxLogHandler` forwards Python `logging` to `self.log_info` / `log_warning` / `log_debug`; the plan is captured from the `Plan` logger and returned in the script output |

Note on plan capture: octoDNS's default plan output (`PlanLogger`) writes the plan to the `Plan` logger and ignores `plan_output_fh`, so both scripts capture that logger explicitly. If your config defines its own `plan_outputs` (e.g. `PlanMarkdown`), that output is included too.

### Safety properties

- **Config-path allowlist.** `config_files` paths must resolve (symlinks included) inside an allowed directory: the default configs' directory by default; setting `NETOSYNC_ALLOWED_CONFIG_DIRS` in the RQ worker environment (`:`-separated on POSIX) replaces that list entirely, so it can also revoke the default directory. An octoDNS config names arbitrary provider classes and fetches `env/NAME` secrets from the worker environment, so an unrestricted path field would let anyone who can *run* the script execute any config on the box with the worker's credentials. All paths are validated before anything syncs.
- **Fail-closed input.** An explicitly submitted empty or invalid `config_files` value is an error, never a silent fallback to the production defaults. Only a payload with no `config_files` key at all (an Event Rule) uses `DEFAULT_CONFIG_FILES`. `commit` must be a real bool.
- **Config-relative paths.** Relative provider directories inside a config are resolved relative to the config file's directory, not the worker's CWD. (The `octodns-sync` CLI resolves them relative to *its* CWD — see the local CLI example below.) Absolute directories are still recommended for production configs.
- **Serialized runs.** An advisory file lock (`NETOSYNC_LOCK_FILE`, default `/tmp/octodns-sync.lock`, opened `O_NOFOLLOW` mode 0600, bounded wait via `NETOSYNC_LOCK_TIMEOUT`, default 300s) prevents UI/scheduled/Event Rule runs from interleaving on the same host. It does not coordinate across multiple worker hosts. Config files are re-checked by inode before use, so a file swapped after validation is refused.
- **Event Rule debounce.** If a commit succeeded within `NETOSYNC_EVENT_COOLDOWN` seconds (default 60, `0` disables), further Event Rule runs are skipped instead of publishing again. State lives beside the lock file (`NETOSYNC_STATE_FILE` overrides).
- **Bounded, scrubbed output.** Returned output is truncated at 100k characters, forwarded log messages are capped, and credential-looking substrings (`://user:pass@`, `token=...`) are redacted from errors and forwarded logs.
- **Partial-apply reporting.** If one config applies and a later one fails, the raised error contains the per-config outcome summary (including what applied) and the captured plans, instead of discarding them.

### Important Event Rule (Automation Hook) Detail

When you run a Custom Script from the NetBox UI, `data` contains your script's form fields (`config_files`, eligible/checksum, `quiet`, `debug`, `force`). When NetBox triggers the same script from an **Event Rule**, `data` is the serialized NetBox object (for example an IP Address or DNS record dict) rather than the form fields, and `commit` is `True` — `commit_default = False` only sets the form checkbox and does not apply. The scripts detect the missing `config_files` key and fall back to `DEFAULT_CONFIG_FILES` with `quiet=True`, `force=False`.

⚠️ That means **any triggering object change publishes all pending source changes for both default configs**, with no debounce and no zone scoping, and the user whose edit triggered the rule may not hold DNS-publish rights. Only wire an Event Rule to this script if that blast radius is intended.

## Alternate: `scripts/octodns_lite.py`

[`scripts/octodns_lite.py`](scripts/octodns_lite.py) is a stripped-down alternate to the full script, held to a hard cap of **20 lines** (enforced by a test). It keeps the same `OctoDNSSync` class name, the same `DEFAULT_CONFIG_FILES`, the same safety core (allowlist, fail-closed input, plan capture, outcome summary on failure, run lock, config-relative paths, `force` toggle, Event Rule fallback), and the same dry-run/commit behavior. What it drops:

| Aspect | `octodns_sync.py` (full) | `octodns_lite.py` (alternate) |
| --- | --- | --- |
| Logging | Forwards Python `logging` into the NetBox log panel via `NetBoxLogHandler` (ERROR records become warnings so a recovering provider doesn't mark the job failed) | Only per-config success/failure lines; other octoDNS records go to the worker log |
| `quiet` / `debug` toggles | Form fields mirroring `octodns-sync --quiet` / `--debug` | No fields; logger levels are restored after the run |
| Plan output | Captured from the `Plan` logger and returned in the script output | Same |
| Missing/invalid config | All paths validated up front; nothing syncs if any is bad | Same |
| Sync failure in one config | Remaining configs still run; raised error contains every config's outcome and plans | Same |
| Config list parsing | Newline-separated string or list/tuple of paths | Same |

Use the full version when you want progress visible in the NetBox UI. Use the lite version when you want the smallest script to audit and are fine reading octoDNS output from the worker logs — for example when an Event Rule triggers the sync and nobody is watching the Output tab anyway. Deploy either file the same way (see [Deploying to NetBox](#deploying-to-netbox)); they are alternatives with the same class and Meta name, so copy only one of them into `SCRIPTS_ROOT`.

## Project Layout

- `scripts/octodns_sync.py` — Pure NetBox Custom Script (only imports `extras.scripts`, `octodns.manager.Manager`, and Python stdlib). Ready to copy into NetBox.
- `scripts/octodns_lite.py` — 20-line alternate with the same safety core and no log forwarding (see above).
- `extras/scripts.py` — Lightweight local shim of NetBox's `extras.scripts` (`Script`, `TextVar`, `BooleanVar`, `self.log_*`, `self.failed`) so `OctoDNSSync` runs locally. It does not simulate form cleaning, DB transactions, or Markdown log rendering.
- `octodns-config/sbci-ns1.yaml` & `octodns-config/sbci-ns2.yaml` — Two octoDNS configs mirroring your dual-nameserver setup using `YamlProvider` as both source and target.
- `zones/source/`, `zones/ns1/`, `zones/ns2/` — Sample `example.com.` zone files with intentional drift so you can observe real diffs and applies locally.
- `run_local.py` — Local test harness supporting dry-run, commit, verbose/debug/force, the lite script, and Event Rule payload simulation.
- `tests/` — Regression tests (`python -m unittest discover -s tests -v`).
- `requirements.txt` — Pinned octoDNS version the scripts are verified against.

## Running Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

1. **Dry-run (default, safe — mirrors `octodns-sync` without `--doit`)**:
   ```bash
   .venv/bin/python run_local.py --verbose
   ```
   Shows the planned changes for `sbci-ns1.yaml` and `sbci-ns2.yaml` without modifying `zones/ns1/` or `zones/ns2/`. Add `--lite` to run the alternate script.

2. **Commit changes (mirrors `octodns-sync --doit`)**:
   ```bash
   .venv/bin/python run_local.py --commit --verbose
   ```
   Applies the sync so `zones/ns1/` and `zones/ns2/` semantically match `zones/source/` (YamlProvider rewrites formatting, so files won't byte-match). This consumes the intentional drift fixture; restore it with `git checkout -- zones/`.

3. **Simulate a NetBox Event Rule (automation hook) payload**:
   ```bash
   .venv/bin/python run_local.py --event-hook            # dry-run locally
   .venv/bin/python run_local.py --event-hook --commit   # what NetBox actually does
   ```
   A real Event Rule run commits. The harness requires the explicit `--commit` before mutating local zone files.

4. **Compare directly against `octodns-sync` CLI**:
   ```bash
   cd octodns-config && ../.venv/bin/octodns-sync --config-file sbci-ns1.yaml --quiet
   ```
   (The CLI resolves relative provider directories against its CWD; the NetBox scripts resolve them against the config file's directory.)

5. **Run the tests**:
   ```bash
   .venv/bin/python -m unittest discover -s tests -v
   ```

## Deploying to NetBox

1. Copy `scripts/octodns_sync.py` (or the lite alternate, `scripts/octodns_lite.py`) into your NetBox `SCRIPTS_ROOT` (for example `/opt/netbox/netbox/scripts/octodns_sync.py`), or upload it under **Customization > Scripts** in the NetBox UI. Copy only one — both define `OctoDNSSync` / "OctoDNS Sync".
2. Verify `DEFAULT_CONFIG_FILES` at the top of the script you copied matches your production paths (`/opt/netbox/octodns-config/sbci-ns1.yaml` and `/opt/netbox/octodns-config/sbci-ns2.yaml`). If your configs live elsewhere, set `NETOSYNC_ALLOWED_CONFIG_DIRS` in the RQ worker's environment to that directory — it replaces the default allowlist entirely, so include every directory that should stay allowed (admin-controlled; never settable by the person running the script).
3. Ensure the `netbox` / `netbox-rq` service user can read the YAML configs and write any required state/credentials. Provider credentials referenced as `env/NAME` in the config are read from the **RQ worker's** environment — provision them there (e.g. a systemd `EnvironmentFile`), keep config files `chmod 600` if they contain inline secrets, and prefer absolute provider directories in production configs.
4. Install the pinned octoDNS (`requirements.txt`) into the NetBox virtualenv, plus any provider packages your configs name.
5. Note for **NetBox v4.7+**: core `extras.scripts` is deprecated in favor of the dedicated NetBox Scripts plugin (core remains supported through v4.8, removal slated for v5.0), though scripts inheriting `Script` follow the same pattern.
