from __future__ import annotations

import builtins

from ..errors import AdapterError
from ..reservation import Reservation


class MemoryAdapter:
    """Keeps reservations in memory. For tests and as a template."""

    def __init__(self, managed_marker: str = ""):
        self.managed_marker = managed_marker
        self.scopes: dict[str, builtins.list[Reservation]] = {}

    def list(self, scope: str) -> builtins.list[Reservation]:
        return [*self.scopes.get(scope, [])]

    def add(self, scope: str, reservation: Reservation) -> None:
        entries = self.scopes.setdefault(scope, [])
        for entry in entries:
            if entry.ip == reservation.ip or entry.mac == reservation.mac:
                raise AdapterError(f"{reservation} collides with {entry}")
        entries.append(reservation)

    def remove(self, scope: str, reservation: Reservation) -> None:
        try:
            self.scopes.get(scope, []).remove(reservation)
        except ValueError as exc:
            raise AdapterError(f"{reservation} not found") from exc
