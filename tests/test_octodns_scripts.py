"""Regression tests for the 2026-12-12 bug hunt findings.

Each test names the finding it covers (H1-H6, M1-M5 in the hunt
report). Runs against the local `extras.scripts` shim and real
octoDNS YamlProvider syncs in temp directories; no NetBox, no network.
"""

import fcntl
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import octodns_lite  # noqa: E402
import octodns_sync  # noqa: E402

SOURCE_ZONE = """---
'':
  - ttl: 300
    type: A
    value: 192.0.2.10
  - ttl: 300
    type: TXT
    value: v=spf1 mx -all
www:
  type: A
  value: 192.0.2.10
"""

TARGET_ZONE = """---
'':
  type: A
  value: 192.0.2.10
stale:
  type: A
  value: 192.0.2.250
www:
  type: A
  value: 192.0.2.99
"""

CONFIG_TEMPLATE = """---
providers:
  config:
    class: octodns.provider.yaml.YamlProvider
    directory: ../zones/source
    default_ttl: 300
    enforce_order: true
    escaped_semicolons: true
  tgt:
    class: octodns.provider.yaml.YamlProvider
    directory: ../zones/{target}
    default_ttl: 300
    enforce_order: true
    escaped_semicolons: true
zones:
  example.com.:
    sources: [config]
    targets: [tgt]
"""


class ScriptTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netosync-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "octodns-config").mkdir()
        for name in ("source", "ns1", "ns2"):
            (self.tmp / "zones" / name).mkdir(parents=True)
        (self.tmp / "zones/source/example.com.yaml").write_text(SOURCE_ZONE)
        (self.tmp / "zones/ns1/example.com.yaml").write_text(TARGET_ZONE)
        (self.tmp / "zones/ns2/example.com.yaml").write_text(TARGET_ZONE)
        self.ns1 = self.tmp / "octodns-config/ns1.yaml"
        self.ns2 = self.tmp / "octodns-config/ns2.yaml"
        self.ns1.write_text(CONFIG_TEMPLATE.format(target="ns1"))
        self.ns2.write_text(CONFIG_TEMPLATE.format(target="ns2"))

        env = mock.patch.dict(
            os.environ,
            {
                "NETOSYNC_ALLOWED_CONFIG_DIRS": str(self.tmp / "octodns-config"),
                "NETOSYNC_LOCK_FILE": str(self.tmp / "sync.lock"),
            },
        )
        env.start()
        self.addCleanup(env.stop)

        # Shim log output is noise in test runs.
        self._stdout = redirect_stdout(io.StringIO())
        self._stdout.__enter__()
        self.addCleanup(self._stdout.__exit__, None, None, None)

    def run_full(self, data, commit=False):
        return octodns_sync.OctoDNSSync().run(data, commit=commit)

    def run_lite(self, data, commit=False):
        return octodns_lite.OctoDNSSync().run(data, commit=commit)


class TestPlanCapture(ScriptTestCase):
    def test_h1_full_plan_in_return_and_no_apply_on_dry_run(self):
        before = (self.tmp / "zones/ns1/example.com.yaml").read_text()
        out = self.run_full({"config_files": str(self.ns1), "quiet": True})
        self.assertIn("Summary:", out)
        self.assertIn("dry-run completed", out)
        self.assertEqual(
            before, (self.tmp / "zones/ns1/example.com.yaml").read_text()
        )

    def test_h1_lite_plan_in_return(self):
        out = self.run_lite({"config_files": str(self.ns1)})
        self.assertIn("Summary:", out)
        self.assertIn("Mode: DRY-RUN", out)


class TestFailClosedInput(ScriptTestCase):
    def test_h3_empty_explicit_config_files_raises(self):
        for module_run in (self.run_full, self.run_lite):
            for value in ("", "  \n ", [], None, 42, [None], [123]):
                with self.subTest(run=module_run.__name__, value=value):
                    with self.assertRaises(ValueError):
                        module_run({"config_files": value})

    def test_h3_non_dict_data_raises(self):
        for module_run in (self.run_full, self.run_lite):
            with self.assertRaises(ValueError):
                module_run(None)

    def test_h3_event_payload_uses_defaults(self):
        with mock.patch.object(
            octodns_sync, "DEFAULT_CONFIG_FILES", [str(self.ns1)]
        ):
            out = self.run_full({"id": 42, "dns_name": "www.example.com"})
        self.assertIn("dry-run completed", out)

    def test_h3_event_payload_cannot_set_force(self):
        # Serialized object carrying force=True must not steer the run:
        # unsafe plan (see TestForce) still refused via event payload.
        self._make_unsafe()
        with mock.patch.object(
            octodns_sync, "DEFAULT_CONFIG_FILES", [str(self.ns1)]
        ):
            with self.assertRaises(RuntimeError):
                self.run_full({"id": 1, "force": True})

    def test_m3_commit_must_be_bool(self):
        for module_run in (self.run_full, self.run_lite):
            with self.assertRaises(TypeError):
                module_run({"config_files": str(self.ns1)}, commit="false")

    def _make_unsafe(self):
        src = "\n".join(
            f"h{i}:\n  type: A\n  value: 192.0.2.{i}" for i in range(5)
        )
        tgt = "\n".join(
            f"h{i}:\n  type: A\n  value: 192.0.2.{i}" for i in range(10)
        )
        (self.tmp / "zones/source/example.com.yaml").write_text("---\n" + src + "\n")
        (self.tmp / "zones/ns1/example.com.yaml").write_text("---\n" + tgt + "\n")


class TestAllowlist(ScriptTestCase):
    def test_h2_config_outside_allowlist_rejected(self):
        outside = self.tmp / "outside.yaml"
        outside.write_text(self.ns1.read_text())
        for module_run in (self.run_full, self.run_lite):
            with self.assertRaises(ValueError) as ctx:
                module_run({"config_files": str(outside)})
            self.assertIn("outside", str(ctx.exception))

    def test_h2_symlink_escape_rejected(self):
        outside = self.tmp / "outside.yaml"
        outside.write_text(self.ns1.read_text())
        link = self.tmp / "octodns-config/link.yaml"
        link.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.run_full({"config_files": str(link)})

    def test_h2_missing_config_rejected_before_any_sync(self):
        missing = self.tmp / "octodns-config/nope.yaml"
        before = (self.tmp / "zones/ns1/example.com.yaml").read_text()
        with self.assertRaises(ValueError):
            self.run_full(
                {"config_files": f"{self.ns1}\n{missing}"}, commit=True
            )
        # Validation happens up front: ns1 must not have applied.
        self.assertEqual(
            before, (self.tmp / "zones/ns1/example.com.yaml").read_text()
        )


class TestForce(ScriptTestCase):
    def setUp(self):
        super().setUp()
        TestFailClosedInput._make_unsafe(self)

    def test_h5_unsafe_dry_run_refused_without_force(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_full({"config_files": str(self.ns1), "quiet": True})
        self.assertIn("force required", str(ctx.exception))
        # The refused plan is still in the raised output.
        self.assertIn("Summary:", str(ctx.exception))

    def test_h5_force_allows_dry_run_and_commit(self):
        out = self.run_full(
            {"config_files": str(self.ns1), "quiet": True, "force": True}
        )
        self.assertIn("dry-run completed", out)
        out = self.run_lite(
            {"config_files": str(self.ns1), "force": True}, commit=True
        )
        self.assertIn("change(s) applied", out)
        zone = (self.tmp / "zones/ns1/example.com.yaml").read_text()
        self.assertNotIn("h9:", zone)


class TestPartialApply(ScriptTestCase):
    def test_h4_failure_summary_includes_applied_config(self):
        broken = self.tmp / "octodns-config/broken.yaml"
        broken.write_text("---\nproviders: [not, a, mapping]\nzones: {}\n")
        before = (self.tmp / "zones/ns1/example.com.yaml").read_text()
        with self.assertRaises(RuntimeError) as ctx:
            self.run_full(
                {"config_files": f"{self.ns1}\n{broken}", "quiet": True},
                commit=True,
            )
        msg = str(ctx.exception)
        self.assertIn("change(s) applied", msg)
        self.assertIn("sync failed", msg)
        self.assertNotEqual(
            before, (self.tmp / "zones/ns1/example.com.yaml").read_text()
        )

    def test_h4_lite_failure_summary_includes_applied_config(self):
        broken = self.tmp / "octodns-config/broken.yaml"
        broken.write_text("---\nproviders: [not, a, mapping]\nzones: {}\n")
        with self.assertRaises(RuntimeError) as ctx:
            self.run_lite(
                {"config_files": f"{self.ns1}\n{broken}"}, commit=True
            )
        self.assertIn("change(s) applied", str(ctx.exception))


class TestRelativePaths(ScriptTestCase):
    def test_h6_relative_dirs_resolve_from_config_dir_not_cwd(self):
        foreign = self.tmp / "foreign"
        foreign.mkdir()
        previous = os.getcwd()
        os.chdir(foreign)
        try:
            out = self.run_full({"config_files": str(self.ns1), "quiet": True})
        finally:
            os.chdir(previous)
        self.assertIn("Summary:", out)
        self.assertFalse((foreign / "zones").exists())


class TestInputHygiene(ScriptTestCase):
    def test_m3_duplicate_configs_run_once(self):
        out = self.run_full(
            {"config_files": f"{self.ns1}\n{self.ns1}", "quiet": True}
        )
        self.assertEqual(out.count("dry-run completed"), 1)

    def test_m3_too_many_configs_rejected(self):
        # Cap applies to distinct configs after dedupe: 17 copies of one
        # config are fine, 17 distinct configs are not.
        out = self.run_full(
            {"config_files": "\n".join([str(self.ns1)] * 17), "quiet": True}
        )
        self.assertEqual(out.count("dry-run completed"), 1)
        many = []
        for i in range(octodns_sync.MAX_CONFIG_FILES + 1):
            cfg = self.tmp / f"octodns-config/c{i}.yaml"
            cfg.write_text(self.ns1.read_text())
            many.append(str(cfg))
        with self.assertRaises(ValueError):
            self.run_full({"config_files": "\n".join(many), "quiet": True})
        with self.assertRaises(ValueError):
            self.run_lite({"config_files": "\n".join(many)})


class TestLogHandler(ScriptTestCase):
    def test_m1_error_record_does_not_mark_failed_and_keeps_traceback(self):
        script = octodns_sync.OctoDNSSync()
        handler = octodns_sync.NetBoxLogHandler(script)
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            record = logging.LogRecord(
                "SomeProvider", logging.ERROR, __file__, 1,
                "provider error", (), sys.exc_info(),
            )
        handler.emit(record)
        self.assertFalse(script.failed)
        levels = [level for level, _ in script.messages]
        self.assertEqual(levels, ["warning"])
        self.assertIn("RuntimeError: boom", script.messages[0][1])

    def test_m1_framework_loggers_not_forwarded(self):
        script = octodns_sync.OctoDNSSync()
        handler = octodns_sync.NetBoxLogHandler(script)
        record = logging.LogRecord(
            "django.db", logging.WARNING, __file__, 1, "noise", (), None
        )
        handler.emit(record)
        self.assertEqual(script.messages, [])


class TestSampleConfigs(ScriptTestCase):
    def test_m5_no_escaped_semicolons_deprecation(self):
        from octodns.manager import Manager

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            Manager(config_file=str(REPO / "octodns-config/sbci-ns1.yaml"))
        offenders = [
            str(w.message) for w in caught if "escaped_semicolons" in str(w.message)
        ]
        self.assertEqual(offenders, [])


class TestRunLocalHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netosync-harness-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(
            REPO,
            self.tmp / "repo",
            ignore=shutil.ignore_patterns(
                ".git", "__pycache__", ".venv", "tests"
            ),
        )
        self.repo = self.tmp / "repo"

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "run_local.py", *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_m2_event_hook_does_not_commit_without_flag(self):
        before = (self.repo / "zones/ns1/example.com.yaml").read_text()
        result = self._run("--event-hook")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("real Event Rule run commits", result.stdout)
        self.assertEqual(
            before, (self.repo / "zones/ns1/example.com.yaml").read_text()
        )

    def test_event_hook_commit_applies(self):
        before = (self.repo / "zones/ns1/example.com.yaml").read_text()
        result = self._run("--event-hook", "--commit", "--force")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ignored in --event-hook", result.stdout)
        self.assertNotEqual(
            before, (self.repo / "zones/ns1/example.com.yaml").read_text()
        )

    def test_m4_lite_dry_run_shows_plan(self):
        result = self._run("--lite")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Summary:", result.stdout)

    def test_m4_full_dry_run_shows_plan(self):
        result = self._run("--verbose")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Summary:", result.stdout)


class TestHunt2(ScriptTestCase):
    """Regression tests for the second bug hunt (post-lite-compression)."""

    def _cfg_with(self, name, extra):
        cfg = self.tmp / "octodns-config" / name
        cfg.write_text(self.ns1.read_text() + extra)
        return cfg

    def test_lite_line_cap(self):
        lines = (REPO / "scripts/octodns_lite.py").read_text().splitlines()
        self.assertLessEqual(len(lines), 20)

    def test_lite_job_timeout(self):
        self.assertEqual(octodns_lite.OctoDNSSync.Meta.job_timeout, 1800)

    def test_lite_env_trailing_colon_does_not_allow_cwd(self):
        outside = self.tmp / "outside.yaml"
        outside.write_text(
            self.ns1.read_text().replace("../zones", "zones")
        )
        with mock.patch.dict(
            os.environ,
            {"NETOSYNC_ALLOWED_CONFIG_DIRS": str(self.tmp / "octodns-config") + ":"},
        ):
            cwd = os.getcwd()
            os.chdir(self.tmp)
            try:
                with self.assertRaises(ValueError):
                    self.run_lite({"config_files": str(outside)})
            finally:
                os.chdir(cwd)

    def test_plan_markdown_captured_both(self):
        cfg = self._cfg_with(
            "md.yaml",
            "manager:\n  plan_outputs:\n"
            "    md: {class: octodns.provider.plan.PlanMarkdown}\n",
        )
        self.assertIn("Summary", self.run_lite({"config_files": str(cfg)}))
        self.assertIn(
            "Summary",
            self.run_full({"config_files": str(cfg), "quiet": True}),
        )

    def test_plan_logger_debug_level_captured_both(self):
        cfg = self._cfg_with(
            "dbg.yaml",
            "manager:\n  plan_outputs:\n"
            "    pl: {class: octodns.provider.plan.PlanLogger, level: debug}\n",
        )
        self.assertIn("Summary", self.run_lite({"config_files": str(cfg)}))
        self.assertIn(
            "Summary",
            self.run_full({"config_files": str(cfg), "quiet": True}),
        )

    def test_plan_not_duplicated_full(self):
        cfg = self._cfg_with(
            "both.yaml",
            "manager:\n  plan_outputs:\n"
            "    pl: {class: octodns.provider.plan.PlanLogger}\n"
            "    md: {class: octodns.provider.plan.PlanMarkdown}\n",
        )
        out = self.run_full({"config_files": str(cfg), "quiet": True})
        self.assertEqual(out.count("Summary:"), 1)

    def test_lite_plan_logger_state_restored(self):
        plan = logging.getLogger("Plan")
        plan.setLevel(logging.WARNING)
        plan.propagate = True
        try:
            self.run_lite({"config_files": str(self.ns1)})
            self.assertEqual(plan.level, logging.WARNING)
            self.assertTrue(plan.propagate)
        finally:
            plan.setLevel(logging.NOTSET)

    def test_lite_force_must_be_bool(self):
        with self.assertRaises(ValueError):
            self.run_lite({"config_files": str(self.ns1), "force": "true"})

    def test_env_override_revokes_defaults_both(self):
        for module, run in (
            (octodns_sync, self.run_full),
            (octodns_lite, self.run_lite),
        ):
            with mock.patch.object(
                module, "DEFAULT_CONFIG_FILES", [str(self.ns1)]
            ), mock.patch.dict(
                os.environ,
                {"NETOSYNC_ALLOWED_CONFIG_DIRS": "/nonexistent-elsewhere"},
            ):
                with self.assertRaises(ValueError):
                    run({"id": 1})

    def test_bad_lock_path_logs_failure_both(self):
        for module, data in (
            (octodns_sync, {"config_files": str(self.ns1), "quiet": True}),
            (octodns_lite, {"config_files": str(self.ns1)}),
        ):
            with mock.patch.dict(
                os.environ,
                {"NETOSYNC_LOCK_FILE": str(self.tmp / "nope/lock")},
            ):
                script = module.OctoDNSSync()
                with self.assertRaises(RuntimeError):
                    script.run(data, commit=False)
                self.assertTrue(script.failed)

    def test_eligible_targets_scopes_sync(self):
        out = self.run_lite(
            {"config_files": str(self.ns1), "eligible_targets": "nope"}
        )
        self.assertNotIn("Summary", out)
        out = self.run_full(
            {
                "config_files": str(self.ns1),
                "quiet": True,
                "eligible_zones": "example.com.",
            }
        )
        self.assertIn("Summary", out)

    def test_redaction(self):
        self.assertNotIn(
            "hunter2",
            octodns_sync._redact("https://user:hunter2@example.com/?token=abc123"),
        )
        self.assertNotIn(
            "abc123",
            octodns_sync._redact("https://user:hunter2@example.com/?token=abc123"),
        )


class TestHardening(ScriptTestCase):
    def test_lock_contention_times_out_both(self):
        lock_path = self.tmp / "sync.lock"
        with open(lock_path, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            with mock.patch.dict(
                os.environ, {"NETOSYNC_LOCK_TIMEOUT": "1"}
            ):
                for run, data in (
                    (self.run_full, {"config_files": str(self.ns1),
                                     "quiet": True}),
                    (self.run_lite, {"config_files": str(self.ns1)}),
                ):
                    start = time.monotonic()
                    with self.assertRaises(RuntimeError) as ctx:
                        run(data)
                    self.assertIn("another octoDNS sync", str(ctx.exception))
                    self.assertLess(time.monotonic() - start, 10)

    def test_lock_symlink_rejected_both(self):
        target = self.tmp / "target"
        target.write_text("x")
        link = self.tmp / "sync.lock"
        link.symlink_to(target)
        for run, data in (
            (self.run_full, {"config_files": str(self.ns1), "quiet": True}),
            (self.run_lite, {"config_files": str(self.ns1)}),
        ):
            with self.assertRaises(RuntimeError):
                run(data)

    def test_event_debounce_skips_then_cooldown_zero_runs(self):
        for module, run in (
            (octodns_sync, self.run_full),
            (octodns_lite, self.run_lite),
        ):
            state = self.tmp / "sync.lock.last-success"
            if state.exists():
                state.unlink()
            with mock.patch.object(
                module, "DEFAULT_CONFIG_FILES", [str(self.ns1)]
            ), mock.patch.dict(
                os.environ, {"NETOSYNC_EVENT_COOLDOWN": "60"}
            ):
                out = run({"id": 1}, commit=True)
                self.assertIn("applied", out)
                out = run({"id": 2}, commit=True)
                self.assertIn("skipped", out)
            with mock.patch.object(
                module, "DEFAULT_CONFIG_FILES", [str(self.ns1)]
            ), mock.patch.dict(
                os.environ, {"NETOSYNC_EVENT_COOLDOWN": "0"}
            ):
                out = run({"id": 3}, commit=True)
                self.assertIn("applied", out)

    def test_checksum_mismatch_refused(self):
        cfg = self.tmp / "octodns-config/ck.yaml"
        cfg.write_text(
            self.ns1.read_text()
            + "manager:\n  enable_checksum: true\n"
        )
        out = self.run_lite({"config_files": str(cfg)})
        self.assertIn("checksum=", out)
        checksum = [
            line.split("checksum=")[1].strip()
            for line in out.splitlines()
            if "checksum=" in line
        ][0]
        with self.assertRaises(RuntimeError):
            self.run_lite(
                {"config_files": str(cfg), "checksum": "deadbeef"},
                commit=True,
            )
        out = self.run_lite(
            {"config_files": str(cfg), "checksum": checksum}, commit=True
        )
        self.assertIn("applied", out)
        # A checksum on a dry-run must never reach octoDNS (it would
        # apply); both scripts refuse it.
        with self.assertRaises(ValueError):
            self.run_lite({"config_files": str(cfg), "checksum": checksum})
        with self.assertRaises(ValueError):
            self.run_full(
                {"config_files": str(cfg), "quiet": True,
                 "checksum": checksum}
            )

    def _checksums(self, out):
        return [
            line.split("checksum=")[1].strip()
            for line in out.splitlines()
            if "checksum=" in line
        ]

    def test_checksum_binds_without_config_enable_checksum(self):
        # Neither fixture config sets manager.enable_checksum; the
        # scripts force it, so a dry-run still emits a checksum and
        # a bogus one cannot slip through as a placebo.
        for run in (self.run_lite, self.run_full):
            with self.subTest(run=run.__name__):
                data = {"config_files": str(self.ns1), "quiet": True}
                out = run(data)
                checksums = self._checksums(out)
                self.assertEqual(len(checksums), 1)
                with self.assertRaises(RuntimeError):
                    run(
                        {**data, "checksum": "deadbeef" * 8},
                        commit=True,
                    )
                # The refused commit applied nothing.
                self.assertIn(
                    "stale",
                    (self.tmp / "zones/ns1/example.com.yaml").read_text(),
                )
                out = run(
                    {**data, "checksum": checksums[0]}, commit=True
                )
                self.assertIn("applied", out)
                # Reset the target for the other script.
                (self.tmp / "zones/ns1/example.com.yaml").write_text(
                    TARGET_ZONE
                )

    def test_checksum_count_must_match_config_count(self):
        # One checksum for two configs used to apply the first and
        # fail the second; now it is refused before anything syncs.
        both = f"{self.ns1}\n{self.ns2}"
        for run in (self.run_lite, self.run_full):
            with self.subTest(run=run.__name__):
                with self.assertRaises(ValueError):
                    run(
                        {
                            "config_files": both,
                            "quiet": True,
                            "checksum": "deadbeef" * 8,
                        },
                        commit=True,
                    )
                for zone in ("ns1", "ns2"):
                    self.assertIn(
                        "stale",
                        (
                            self.tmp / f"zones/{zone}/example.com.yaml"
                        ).read_text(),
                    )

    def test_per_config_checksums_apply_both(self):
        # Distinct ns2 target so the two plans (and checksums)
        # differ and order actually matters.
        ns2_zone = self.tmp / "zones/ns2/example.com.yaml"
        ns2_zone.write_text(
            TARGET_ZONE.replace("192.0.2.99", "192.0.2.98")
        )
        both = f"{self.ns1}\n{self.ns2}"
        out = self.run_full({"config_files": both, "quiet": True})
        checksums = self._checksums(out)
        self.assertEqual(len(checksums), 2)
        self.assertNotEqual(checksums[0], checksums[1])
        # Swapped order must not apply either config.
        with self.assertRaises(RuntimeError):
            self.run_full(
                {
                    "config_files": both,
                    "quiet": True,
                    "checksum": ",".join(reversed(checksums)),
                },
                commit=True,
            )
        out = self.run_lite(
            {
                "config_files": both,
                "checksum": "\n".join(checksums),
            },
            commit=True,
        )
        self.assertEqual(out.count("applied"), 2)
        for zone in ("ns1", "ns2"):
            self.assertNotIn(
                "stale",
                (self.tmp / f"zones/{zone}/example.com.yaml").read_text(),
            )

    def test_eligible_sources_scopes_sync(self):
        out = self.run_full(
            {
                "config_files": str(self.ns1),
                "quiet": True,
                "eligible_sources": "config",
            }
        )
        self.assertIn("Summary", out)


if __name__ == "__main__":
    unittest.main()
