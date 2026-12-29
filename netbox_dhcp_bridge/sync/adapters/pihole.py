from __future__ import annotations

import builtins
import re
import time
from ipaddress import IPv4Address
from typing import Any

from ..errors import AdapterError, ConfigError, InvalidReservation
from ..reservation import Reservation, normalize_mac
from .common import check_free, check_hostname, check_url, parse_scope, request

# Pi-hole restarts its DNS and DHCP service after a change.
RESTART_TIMEOUT = 60


class PiholeAdapter:
    """Pi-hole 6, using its REST API.

    Pi-hole keeps all reservations as a list of dnsmasq "dhcp-host" lines and
    restarts after each change. So changes are collected and written at once.
    A line has no comment, so a dnsmasq tag marks the entries of the bridge.
    """

    def __init__(
        self,
        managed_marker: str,
        *,
        url: str,
        password: str = "",
        verify: bool | str = True,
        timeout: float = 10,
    ):
        self._url = check_url(url)
        self._password = password
        self._verify = verify
        self._timeout = timeout
        self._sid: str | None = None
        self._original: builtins.list[str] | None = None
        self._lines: builtins.list[str] = []
        tag = re.sub(r"[^a-z0-9]+", "-", managed_marker.lower()).strip("-")
        if not tag:
            raise ConfigError("'managed_marker' needs a letter or digit")
        self._tag = f"set:{tag}"

    def list(self, scope: str) -> builtins.list[Reservation]:
        network = parse_scope(scope)
        found = []
        for line in self._current():
            found += [r for r in self._parse(line) if r.ip in network]
        return found

    def add(self, scope: str, reservation: Reservation) -> None:
        check_hostname(reservation)
        network = parse_scope(scope)
        if reservation.ip not in network:
            raise AdapterError(f"{reservation} is outside of {scope}")
        lines = self._current()
        for line in lines:
            if parsed := self._parse(line):
                check_free(reservation, network, parsed)
            elif {str(reservation.ip), reservation.mac} & {*_fields(line.lower())}:
                raise AdapterError(f"{reservation} collides with '{line}'")
        parts = [reservation.mac, self._tag, str(reservation.ip)]
        if reservation.hostname:
            parts.append(reservation.hostname)
        self._stage([*lines, ",".join(parts)])

    def remove(self, scope: str, reservation: Reservation) -> None:
        lines = self._current()
        for i, line in enumerate(lines):
            parsed = self._parse(line)
            # Leave lines with several MAC addresses alone.
            if len(parsed) == 1 and (parsed[0], parsed[0].managed) == (
                reservation,
                reservation.managed,
            ):
                self._stage(lines[:i] + lines[i + 1 :])
                return
        raise AdapterError(f"{reservation} not found or changed on the server")

    def commit(self, scope: str) -> None:
        original, lines = self._original, self._lines
        self._original = None
        # A restored entry may be at another position, that is no reason to restart.
        if original is None or sorted(original) == sorted(lines):
            return
        if self._read() != original:
            raise AdapterError("reservations were changed by someone else, not saved")
        start = time.monotonic()
        self._call("PATCH", "config", {"config": {"dhcp": {"hosts": lines}}})
        self._wait_for_restart(start)

    def close(self) -> None:
        self._original = None
        if self._sid:
            try:
                self._call("DELETE", "auth")
            except AdapterError:
                pass  # The session expires by itself.
            self._sid = None

    def _current(self) -> builtins.list[str]:
        return self._read() if self._original is None else self._lines

    def _stage(self, lines: builtins.list[str]) -> None:
        if self._original is None:
            self._original = self._read()
        self._lines = lines

    def _read(self) -> builtins.list[str]:
        body = self._call("GET", "config/dhcp/hosts")
        try:
            return builtins.list(body["config"]["dhcp"]["hosts"])
        except (KeyError, TypeError) as exc:
            raise AdapterError("unexpected answer from Pi-hole") from exc

    def _parse(self, line: str) -> builtins.list[Reservation]:
        """Return one reservation per MAC address, none if the IPv4 is missing."""
        macs, ip, hostname = [], None, ""
        fields = _fields(line)
        for field in fields:
            try:
                macs.append(normalize_mac(field))
                continue
            except InvalidReservation:
                pass
            try:
                ip = IPv4Address(field)
                continue
            except ValueError:
                pass
            if (
                field
                and not re.match(r"(id|set|tag|net):|\[", field)
                and not re.fullmatch(r"\d+[smhdw]?|infinite|ignore", field)
            ):
                hostname = field
        if ip is None:
            return []
        # The bridge never writes several MAC addresses in one line.
        managed = self._tag in fields and len(macs) == 1
        return [Reservation(ip, mac, hostname, managed) for mac in macs]

    def _wait_for_restart(self, start: float) -> None:
        while time.monotonic() - start < RESTART_TIMEOUT:
            time.sleep(1)
            elapsed = time.monotonic() - start
            try:
                uptime = self._call("GET", "info/ftl")["ftl"]["uptime"] / 1000
            except AdapterError:
                self._sid = None  # Sessions may be gone after the restart.
            except (KeyError, TypeError) as exc:
                raise AdapterError("unexpected answer from Pi-hole") from exc
            else:
                if uptime < elapsed:
                    return
        raise AdapterError("saved, but Pi-hole did not come back after its restart")

    def _login(self) -> None:
        body = self._send("POST", "auth", {"password": self._password})
        self._sid = (body.get("session") or {}).get("sid")

    def _call(self, method: str, path: str, data: Any = None) -> dict[str, Any]:
        if self._sid is None and self._password:
            self._login()
        return self._send(method, path, data)

    def _send(self, method: str, path: str, data: Any = None) -> dict[str, Any]:
        response = request(
            method,
            f"{self._url}/api/{path}",
            json=data,
            headers={"X-FTL-SID": self._sid} if self._sid else {},
            verify=self._verify,
            timeout=self._timeout,
        )
        if response.status_code == 204:
            return {}
        try:
            body = response.json()
        except ValueError as exc:
            raise AdapterError(
                f"unexpected answer, HTTP status {response.status_code}"
            ) from exc
        if response.status_code == 401:
            raise AdapterError("Pi-hole denied access, check the password")
        if not response.ok:
            error = body.get("error") if isinstance(body, dict) else None
            error = error if isinstance(error, dict) else {}
            text = " - ".join(
                str(error[k]) for k in ("message", "hint") if error.get(k)
            )
            raise AdapterError(text or f"HTTP status {response.status_code}")
        return body


def _fields(line: str) -> builtins.list[str]:
    return [field.strip() for field in line.split(",")]
