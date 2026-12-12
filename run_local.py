#!/usr/bin/env python3
"""Local test runner for the NetBox `OctoDNSSync` Custom Script (no NetBox required)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "scripts"))

import octodns_lite  # noqa: E402
import octodns_sync  # noqa: E402

LOCAL_DEFAULT_CONFIGS = [
    str(BASE_DIR / "octodns-config" / "sbci-ns1.yaml"),
    str(BASE_DIR / "octodns-config" / "sbci-ns2.yaml"),
]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the NetBox OctoDNSSync Custom Script locally without NetBox."
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        default=False,
        help=(
            "Simulate checking 'Commit changes' in NetBox (runs with dry_run=False "
            "/ --doit)."
        ),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False,
        help="Disable --quiet mode (sets octoDNS root logging level to INFO).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        default=False,
        help=(
            "Mirror `octodns-sync --debug` (full script only; overrides "
            "--verbose/quiet)."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Mirror `octodns-sync --force` (apply plans over safety thresholds).",
    )
    parser.add_argument(
        "--lite",
        action="store_true",
        default=False,
        help="Run scripts/octodns_lite.py instead of the full script.",
    )
    parser.add_argument("--zones", default="", help="Eligible zones (comma list).")
    parser.add_argument("--sources", default="", help="Eligible sources (comma list).")
    parser.add_argument("--targets", default="", help="Eligible targets (comma list).")
    parser.add_argument(
        "--checksum", default="", help="Plan checksum from a reviewed dry-run."
    )
    parser.add_argument(
        "--event-hook",
        action="store_true",
        default=False,
        help=(
            "Simulate a NetBox Event Rule trigger: passes a serialized NetBox object "
            "as `data` (instead of UI form variables). In real NetBox this commits; "
            "locally it only commits if you also pass --commit."
        ),
    )
    parser.add_argument(
        "--configs",
        nargs="+",
        default=LOCAL_DEFAULT_CONFIGS,
        help=(
            "Override octoDNS YAML config files to run (relative to the current "
            "directory)."
        ),
    )
    args = parser.parse_args()

    # Resolve config paths against the invocation directory before any
    # chdir, so relative --configs mean what the caller expects.
    configs = [str(Path(c).expanduser().resolve()) for c in args.configs]

    # Local harness only: allow the chosen configs' directories through
    # the scripts' allowlist. In NetBox this is set in the RQ worker
    # environment by an admin, never by the person running the script.
    allowed = {str(Path(c).parent) for c in configs}
    allowed.add(str(BASE_DIR / "octodns-config"))
    existing = os.environ.get("NETOSYNC_ALLOWED_CONFIG_DIRS")
    if existing:
        allowed.update(existing.split(os.pathsep))
    os.environ["NETOSYNC_ALLOWED_CONFIG_DIRS"] = os.pathsep.join(sorted(allowed))

    os.environ.setdefault("NETOSYNC_EVENT_COOLDOWN", "0")
    module = octodns_lite if args.lite else octodns_sync
    script = module.OctoDNSSync()
    if args.event_hook:
        # In production, Event Rules pass the serialized model object in
        # `data` (no form fields) with commit=True, so the script falls
        # back to DEFAULT_CONFIG_FILES and publishes. Patch the defaults
        # to our local test configs, but require an explicit --commit
        # before mutating anything locally.
        module.DEFAULT_CONFIG_FILES = list(configs)
        data = {
            "id": 42,
            "address": "192.0.2.10/32",
            "dns_name": "www.example.com",
            "status": "active",
        }
        commit = args.commit
        ignored = [
            name
            for name, value in (
                ("--force", args.force),
                ("--zones", args.zones),
                ("--sources", args.sources),
                ("--targets", args.targets),
                ("--checksum", args.checksum),
            )
            if value
        ]
        if ignored:
            print(
                f"NOTE: {', '.join(ignored)} ignored in --event-hook "
                "mode (Event Rules pass no form fields)."
            )
        print("Simulating NetBox Event Rule payload:", data)
        if not commit:
            print(
                "NOTE: a real Event Rule run commits (commit=True). "
                "Pass --commit to reproduce that locally; dry-running."
            )
    else:
        data = {
            "config_files": "\n".join(configs),
            "force": args.force,
            "eligible_zones": args.zones,
            "eligible_sources": args.sources,
            "eligible_targets": args.targets,
            "checksum": args.checksum,
        }
        if args.lite and (args.verbose or args.debug):
            print("NOTE: --verbose/--debug have no effect with --lite.")
        if not args.lite:
            data["quiet"] = not args.verbose
            data["debug"] = args.debug
        commit = args.commit

    print("-" * 60)
    try:
        output = script.run(data=data, commit=commit)
    except (RuntimeError, ValueError, TypeError) as exc:
        print("-" * 60)
        print("NetBox Script Output (failed):")
        print(exc)
        return 1
    print("-" * 60)
    print("NetBox Script Output:")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
