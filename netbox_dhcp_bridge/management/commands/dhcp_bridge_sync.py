from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from netbox_dhcp_bridge.runner import sync_server
from netbox_dhcp_bridge.settings import parse_settings
from netbox_dhcp_bridge.sync.errors import BridgeError


class Command(BaseCommand):
    help = "Sync host reservations to the DHCP servers. Only shows changes by default."

    def add_arguments(self, parser):
        parser.add_argument("--server", help="only this server")
        parser.add_argument("--apply", action="store_true", help="write the changes")
        parser.add_argument(
            "--adopt",
            action="store_true",
            help="take over unmanaged entries that match NetBox exactly",
        )

    def handle(self, *args, **options):
        try:
            servers = parse_settings(settings.PLUGINS_CONFIG["netbox_dhcp_bridge"])
        except BridgeError as exc:
            raise CommandError(str(exc)) from exc
        if name := options["server"]:
            if name not in servers:
                raise CommandError(f"no server '{name}' in the settings")
            servers = {name: servers[name]}
        if not servers:
            raise CommandError("no servers configured")
        if options["apply"] and (
            locked := [s.name for s in servers.values() if s.dry_run]
        ):
            raise CommandError(
                f"dry_run is on in the settings for: {', '.join(locked)}. "
                "Nothing was changed."
            )

        results = [self._sync(server, options) for server in servers.values()]
        if not all(results):
            raise CommandError("finished with problems, see above")

    def _sync(self, server, options) -> bool:
        try:
            source, scopes = sync_server(
                server, apply=options["apply"], adopt=options["adopt"]
            )
        except BridgeError as exc:
            self.stderr.write(self.style.ERROR(f"{server.name}: {exc}"))
            return False
        for problem in source.problems:
            self.stderr.write(self.style.WARNING(f"{server.name}: {problem}"))
        ok = not source.problems
        for scope, result in scopes:
            if isinstance(result, BridgeError):
                self.stderr.write(self.style.ERROR(f"{server.name}: {result}"))
                ok = False
            else:
                self._report(f"{server.name} / {scope}", result, options["verbosity"])
                ok = ok and result.ok
        return ok

    def _report(self, label, result, verbosity) -> None:
        plan = result.plan
        mode = "dry run, nothing changed" if result.dry_run else "applied"
        self.stdout.write(f"{label} ({mode})")
        for change in plan.changes:
            done = result.dry_run or change in result.applied
            self.stdout.write(f"  {change}" + ("" if done else " [failed]"))
        for want, blocker in plan.conflicts:
            self.stdout.write(
                self.style.WARNING(f"  conflict {want}, unmanaged entry: {blocker}")
            )
        for error in result.errors:
            self.stdout.write(self.style.ERROR(f"  error {error}"))
        for title, entries in (
            ("adoptable with --adopt", plan.adoptable),
            ("only on the DHCP server, not touched", plan.foreign),
            ("kept, NetBox data incomplete", plan.kept),
        ):
            if entries:
                self.stdout.write(f"  {len(entries)} {title}")
                if verbosity > 1:
                    for entry in sorted(entries, key=lambda r: r.ip):
                        self.stdout.write(f"    {entry}")
        self.stdout.write(
            f"  {len(plan.changes)} changes, {plan.unchanged} already in sync"
        )
