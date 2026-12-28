from core.exceptions import JobFailed
from django.conf import settings
from netbox.jobs import JobRunner

from .runner import sync_server
from .settings import parse_automation, parse_settings
from .sync.errors import BridgeError


class SyncJob(JobRunner):
    """Sync all servers. Scheduled with the interval from the settings."""

    class Meta:
        name = "DHCP Bridge sync"

    def run(self, *args, **kwargs):
        config = settings.PLUGINS_CONFIG["netbox_dhcp_bridge"]
        try:
            if self.job.interval and not parse_automation(config).interval:
                # Switched off since this run was scheduled. End the series.
                self.job.interval = None
                self.logger.info("Interval is off in the settings, not syncing")
                return
            servers = parse_settings(config)
        except BridgeError as exc:
            self.logger.error(f"Settings: {exc}")
            raise JobFailed() from exc

        failed = False
        for server in servers.values():
            self.logger.info(f"Server {server.name}")
            try:
                report = sync_server(server, apply=True)
            except BridgeError as exc:
                self.logger.error(f"{server.name}: {exc}")
                failed = True
                continue
            for level, text in report.lines():
                self.logger.log(level, text)
            failed = failed or report.failed
        if failed:
            raise JobFailed()


class ChangeSyncJob(SyncJob):
    """Started by a change in NetBox."""

    class Meta:
        name = "DHCP Bridge sync after change"
