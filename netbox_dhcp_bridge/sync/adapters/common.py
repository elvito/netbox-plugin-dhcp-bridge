"""Helpers for adapters that use HTTP."""

import re
import warnings
from ipaddress import IPv4Network
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import InsecureRequestWarning

from ..errors import AdapterError, ConfigError
from ..reservation import Reservation


def check_url(url: str) -> str:
    parts = urlsplit(url if isinstance(url, str) else "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("'url' needs a scheme and a host name")
    return url.rstrip("/")


def parse_scope(scope: str) -> IPv4Network:
    """For servers whose reservations do not belong to a named scope."""
    try:
        return IPv4Network(scope)
    except ValueError as exc:
        raise ConfigError(
            f"scope '{scope}': this server type needs the subnet as scope name"
        ) from exc


def request(
    method: str, url: str, *, verify: bool | str, timeout: float, **kwargs
) -> requests.Response:
    """Send a request without following redirects. The caller checks the status."""
    try:
        with warnings.catch_warnings():
            if verify is False:
                # Chosen in the settings, no need to repeat it on every request.
                warnings.simplefilter("ignore", InsecureRequestWarning)
            response = requests.request(
                method,
                url,
                verify=verify,
                timeout=timeout,
                allow_redirects=False,
                **kwargs,
            )
    except (requests.RequestException, OSError) as exc:
        host = urlsplit(url).netloc
        raise AdapterError(f"cannot reach {host}: {exc}") from exc
    if response.is_redirect:
        target = urlsplit(response.headers["Location"])
        raise AdapterError(
            f"server redirects to {target.scheme}://{target.netloc}{target.path}, "
            "check 'url'"
        )
    return response


def check_free(
    new: Reservation, network: IPv4Network, existing: list[Reservation]
) -> None:
    """A device may have one reservation in each network."""
    for entry in existing:
        if entry.ip == new.ip or (entry.mac == new.mac and entry.ip in network):
            raise AdapterError(f"{new} collides with {entry}")


def check_hostname(reservation: Reservation) -> None:
    """Keep characters out that have a meaning in dnsmasq's configuration."""
    if not re.fullmatch(r"[a-z0-9_.-]*", reservation.hostname):
        raise AdapterError(f"{reservation}: host name not allowed")
