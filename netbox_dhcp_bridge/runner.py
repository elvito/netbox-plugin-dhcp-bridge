"""Sync all scopes of one DHCP server. Used by the command."""

from collections.abc import Iterator

from .settings import ServerSettings
from .source import Source, load_reservations
from .sync.adapters import create_adapter
from .sync.core import Result, sync_scope
from .sync.errors import BridgeError


def sync_server(
    settings: ServerSettings, *, apply: bool = False, adopt: bool = False
) -> tuple[Source, Iterator[tuple[str, Result | BridgeError]]]:
    """Return the NetBox data and an iterator that syncs scope by scope.

    A failing scope yields its error and does not stop the others. Nothing is
    written unless both apply is set and the settings turn off dry_run.
    """
    source = load_reservations(settings)
    adapter = create_adapter(
        settings.type, settings.resolved_options(), settings.managed_marker
    )

    def run():
        for network, scope in settings.scopes.items():
            wanted = source.scopes[network]
            try:
                yield (
                    scope,
                    sync_scope(
                        adapter,
                        scope,
                        network,
                        wanted.reservations,
                        dry_run=settings.dry_run or not apply,
                        max_deletes=settings.max_deletes,
                        allow_empty=settings.allow_empty,
                        adopt=adopt,
                        keep=wanted.keep,
                    ),
                )
            except BridgeError as exc:
                yield scope, exc

    return source, run()
