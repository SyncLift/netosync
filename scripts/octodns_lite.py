from extras.scripts import Script, TextVar
from octodns.manager import Manager

DEFAULT_CONFIG_FILES = [
    "/opt/netbox/octodns-config/sbci-ns1.yaml",
    "/opt/netbox/octodns-config/sbci-ns2.yaml",
]

class OctoDNSSync(Script):
    class Meta:
        name = "OctoDNS Sync"
        description = "Run octoDNS sync; uncheck 'Commit changes' for a dry-run."
        commit_default = False

    config_files = TextVar(label="Config files", default="\n".join(DEFAULT_CONFIG_FILES), required=False)

    def run(self, data, commit):
        raw = data.get("config_files", "") if isinstance(data, dict) else ""
        paths = [p.strip() for p in raw.splitlines() if p.strip()] or DEFAULT_CONFIG_FILES
        return "\n".join(f"{p}: {Manager(config_file=p).sync(dry_run=not commit)} change(s) applied, dry_run={not commit}" for p in paths)
