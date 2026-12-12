import fcntl, logging, os; from pathlib import Path; from extras.scripts import BooleanVar, Script, TextVar; from octodns.manager import Manager
DEFAULT_CONFIG_FILES = ["/opt/netbox/octodns-config/sbci-ns1.yaml", "/opt/netbox/octodns-config/sbci-ns2.yaml"]
class OctoDNSSync(Script):
    class Meta: name, description, commit_default = "OctoDNS Sync", "Run octoDNS sync; uncheck 'Commit changes' for a dry-run.", False
    config_files, force = TextVar(label="Config files", default="\n".join(DEFAULT_CONFIG_FILES), required=False), BooleanVar(label="Force unsafe plans", default=False, required=False)
    def run(self, data, commit):
        if type(commit) is not bool: raise TypeError(f"commit must be a bool, got {commit!r}")
        if not isinstance(data, dict): raise ValueError(f"Expected dict data, got {type(data).__name__}")
        form, raw = "config_files" in data, data.get("config_files"); items = [l for l in raw.splitlines() if l.strip()] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else None
        if form and (not items or not all(isinstance(i, str) and i.strip() for i in items)): raise ValueError("config_files must list at least one non-empty path")
        allowed = [Path(d).resolve() for d in (os.environ.get("NETOSYNC_ALLOWED_CONFIG_DIRS") or "/opt/netbox/octodns-config").split(os.pathsep)]; paths = list(dict.fromkeys(str(Path(i.strip()).resolve()) for i in (items if form else DEFAULT_CONFIG_FILES)))
        if (bad := [p for p in paths if not (Path(p).is_file() and any(Path(p).is_relative_to(d) for d in allowed))]): raise ValueError(f"Config(s) {bad} are missing or outside the allowed config directories")
        out, plans, buf, failed, cap, plan, cwd = [], [], [], 0, logging.Handler(), logging.getLogger("Plan"), os.getcwd(); cap.emit = lambda r: buf.append(r.getMessage()); plan.setLevel(logging.INFO); lock = open(os.environ.get("NETOSYNC_LOCK_FILE", "/tmp/octodns-sync.lock"), "a+"); fcntl.flock(lock, fcntl.LOCK_EX)
        for p in paths:
            try: plan.addHandler(cap); os.chdir(Path(p).parent); n = Manager(config_file=p).sync(dry_run=not commit, force=form and data.get("force") is True); out.append(f"{p}: " + (f"sync completed ({n} change(s) applied)." if commit else "dry-run completed (no changes applied)."))
            except Exception as e: out.append(f"{p}: sync failed: {e}"); failed += 1
            finally: os.chdir(cwd); plan.removeHandler(cap); plans.append(f"=== {p} ===\n" + "\n".join(buf)); buf.clear()
        res = "\n".join([f"Mode: {'COMMIT (--doit)' if commit else 'DRY-RUN'}", *out, "", *plans])
        if failed: raise RuntimeError(res)
        return res
