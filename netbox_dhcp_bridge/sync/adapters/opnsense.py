from __future__ import annotations

import builtins
from ipaddress import IPv4Address
from typing import Any

from ..errors import AdapterError, ConfigError, InvalidReservation
from ..reservation import Reservation
from .common import check_free, check_hostname, check_url, parse_scope, request


class _OPNsenseAdapter:
    """Common parts of both DHCP services. Changes are saved one by one and
    activated together in commit()."""

    search: str
    create: str
    delete: str
    reconfigure: str

    def __init__(
        self,
        managed_marker: str,
        *,
        url: str,
        key: str,
        secret: str,
        verify: bool | str = True,
        timeout: float = 30,
    ):
        if not key or not secret:
            raise ConfigError("'key' and 'secret' must not be empty")
        self._marker = managed_marker
        self._url = check_url(url)
        self._auth = (key, secret)
        self._verify = verify
        self._timeout = timeout

    def list(self, scope: str) -> builtins.list[Reservation]:
        network = parse_scope(scope)
        return [r for _, r in self._entries() if r.ip in network]

    def add(self, scope: str, reservation: Reservation) -> None:
        check_hostname(reservation)
        network = parse_scope(scope)
        if reservation.ip not in network:
            raise AdapterError(f"{reservation} is outside of {scope}")
        check_free(reservation, network, [r for _, r in self._entries()])
        body = self._call(self.create, self._payload(scope, reservation))
        if body.get("result") != "saved":
            details = body.get("validations") or body.get("result") or "unknown reason"
            raise AdapterError(f"OPNsense rejected {reservation}: {details}")

    def remove(self, scope: str, reservation: Reservation) -> None:
        for row, entry in self._entries():
            if (entry, entry.managed) == (reservation, reservation.managed):
                # Only OPNsense's Dnsmasq has lists of addresses in one entry.
                if "," in f"{row.get('ip')}{row.get('hwaddr')}":
                    raise AdapterError(f"{reservation} is part of a larger entry")
                body = self._call(f"{self.delete}/{row['uuid']}", {})
                if body.get("result") != "deleted":
                    raise AdapterError(f"OPNsense did not delete {reservation}")
                return
        raise AdapterError(f"{reservation} not found or changed on the server")

    def commit(self, scope: str) -> None:
        try:
            status = str(self._call(self.reconfigure, {}).get("status", "")).lower()
        except AdapterError as exc:
            status = str(exc)
        if status != "ok":
            raise AdapterError(
                f"saved, but not active ({status}). Press Apply in OPNsense"
            )

    def _search(self, path: str) -> builtins.list[dict[str, Any]]:
        body = self._call(path, {"current": 1, "rowCount": -1, "searchPhrase": ""})
        rows = body.get("rows")
        if not isinstance(rows, builtins.list) or len(rows) < body.get("total", 0):
            raise AdapterError("unexpected answer from OPNsense")
        return rows

    def _entries(self) -> builtins.list[tuple[dict[str, Any], Reservation]]:
        rows = self._search(self.search)
        try:
            return [(row, entry) for row in rows for entry in self._parse(row)]
        except InvalidReservation as exc:
            raise AdapterError(f"unsupported entry in OPNsense: {exc}") from exc

    def _managed(self, text: str | None) -> bool:
        return (text or "").startswith(self._marker)

    def _call(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        response = request(
            "POST",
            f"{self._url}/api/{path}",
            json=data,
            auth=self._auth,
            verify=self._verify,
            timeout=self._timeout,
        )
        if response.status_code in (401, 403):
            raise AdapterError("OPNsense denied access, check key and privileges")
        try:
            body = response.json()
        except ValueError:
            body = None
        if not response.ok or not isinstance(body, dict):
            raise AdapterError(
                f"{path}: unexpected answer, HTTP status {response.status_code}"
            )
        return body

    def _parse(self, row: dict[str, Any]) -> builtins.list[Reservation]:
        raise NotImplementedError

    def _payload(self, scope: str, reservation: Reservation) -> dict[str, Any]:
        raise NotImplementedError


class OPNsenseDnsmasqAdapter(_OPNsenseAdapter):
    """Services > Dnsmasq DNS & DHCP > Hosts."""

    search = "dnsmasq/settings/search_host"
    create = "dnsmasq/settings/add_host"
    delete = "dnsmasq/settings/del_host"
    reconfigure = "dnsmasq/service/reconfigure"

    def _parse(self, row):
        # Entries without a MAC address are only DNS overrides.
        hostname = ".".join(p for p in (row.get("host"), row.get("domain")) if p)
        ips, macs = _split(row.get("ip")), _split(row.get("hwaddr"))
        # The bridge never writes several addresses in one entry.
        managed = self._managed(row.get("descr")) and len(ips) == len(macs) == 1
        return [
            Reservation(ip, mac, hostname, managed)
            for ip in ips
            if _is_ipv4(ip)
            for mac in macs
        ]

    def _payload(self, scope, reservation):
        host, _, domain = reservation.hostname.partition(".")
        return {
            "host": {
                "host": host,
                "domain": domain,
                "ip": str(reservation.ip),
                "hwaddr": reservation.mac,
                "descr": self._marker,
            }
        }


class OPNsenseKeaAdapter(_OPNsenseAdapter):
    """Services > Kea DHCP > Kea DHCPv4 > Reservations."""

    search = "kea/dhcpv4/search_reservation"
    create = "kea/dhcpv4/add_reservation"
    delete = "kea/dhcpv4/del_reservation"
    reconfigure = "kea/service/reconfigure"

    def _parse(self, row):
        # Reservations by client ID have no MAC address and cannot be compared.
        if not row.get("hw_address") or not row.get("ip_address"):
            return []
        return [
            Reservation(
                row["ip_address"],
                row["hw_address"],
                row.get("hostname") or "",
                self._managed(row.get("description")),
            )
        ]

    def _payload(self, scope, reservation):
        return {
            "reservation": {
                "subnet": self._subnet(scope),
                "ip_address": str(reservation.ip),
                "hw_address": reservation.mac,
                "hostname": reservation.hostname,
                "description": self._marker,
            }
        }

    def _subnet(self, scope: str) -> str:
        for row in self._search("kea/dhcpv4/search_subnet"):
            if row.get("subnet") == str(parse_scope(scope)):
                return row["uuid"]
        raise AdapterError(f"Kea has no subnet {scope}")


def _split(value: str | None) -> builtins.list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _is_ipv4(value: str) -> bool:
    try:
        IPv4Address(value)
    except ValueError:
        return False
    return True
