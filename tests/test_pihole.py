"""Run against a fake server, or a real one if PIHOLE_URL is set.

The real Pi-hole must be a throwaway: all its reservations are replaced. Also
set PIHOLE_PASSWORD.
"""

import os
from ipaddress import IPv4Network

import pytest
from fake import serve

from netbox_dhcp_bridge.sync.adapters import pihole
from netbox_dhcp_bridge.sync.adapters.pihole import PiholeAdapter
from netbox_dhcp_bridge.sync.core import sync_scope
from netbox_dhcp_bridge.sync.errors import AdapterError, ConfigError
from netbox_dhcp_bridge.sync.reservation import Reservation

SCOPE = "192.0.2.0/24"
MARKER = "Managed by test & more"
FOREIGN = [
    "02:00:00:00:00:63,192.0.2.99,manual,24h",
    "02:00:00:00:00:01,198.51.100.5,other-network",
    "id:abc,192.0.2.77",
    "02:00:00:00:00:62,ignore",
    "02:00:00:00:00:61,02:00:00:00:00:60,set:managed-by-test-more,192.0.2.60",
]


def res(ip, mac, name=""):
    return Reservation(f"192.0.2.{ip}", f"02:00:00:00:00:{mac:02x}", name)


class FakePihole:
    def __init__(self):
        self.hosts = []
        self.sessions = set()
        self.logins = self.writes = 0

    def __call__(self, method, path, headers, data):
        if (method, path) == ("POST", "/api/auth"):
            if data["password"] != "secret":
                return 401, {"session": {"valid": False, "sid": None}}
            self.logins += 1
            sid = f"sid{self.logins}"
            self.sessions.add(sid)
            return 200, {"session": {"valid": True, "sid": sid}}
        if headers["X-FTL-SID"] not in self.sessions:
            return 401, {"error": {"key": "unauthorized", "message": "Unauthorized"}}
        if (method, path) == ("DELETE", "/api/auth"):
            self.sessions.remove(headers["X-FTL-SID"])
            return 204, None
        if (method, path) == ("PATCH", "/api/config"):
            hosts = data["config"]["dhcp"]["hosts"]
            if any("rejected" in line for line in hosts):
                return 400, {"error": {"message": "Invalid", "hint": "bad line"}}
            self.hosts = hosts
            self.writes += 1
        if path == "/api/info/ftl":
            return 200, {"ftl": {"uptime": 1}}
        return 200, {"config": {"dhcp": {"hosts": self.hosts}}}


@pytest.fixture
def server():
    return FakePihole()


@pytest.fixture
def options(server, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    if url := os.environ.get("PIHOLE_URL"):
        yield {"url": url, "password": os.environ["PIHOLE_PASSWORD"]}
        return
    monkeypatch.setattr(pihole.time, "sleep", lambda seconds: None)
    with serve(server) as url:
        yield {"url": url, "password": "secret"}


@pytest.fixture
def adapter(options):
    adapter = PiholeAdapter(MARKER, **options)
    write(adapter, FOREIGN)
    yield adapter
    adapter.close()


def write(adapter, lines):
    adapter._stage(list(lines))
    adapter.commit(SCOPE)


def run(adapter, *desired):
    return sync_scope(adapter, SCOPE, IPv4Network(SCOPE), desired, dry_run=False)


def test_full_sync(adapter):
    assert run(adapter, res(11, 1, "a.example.org"), res(12, 2), res(13, 3)).ok
    assert adapter._read() == [
        *FOREIGN,
        "02:00:00:00:00:01,set:managed-by-test-more,192.0.2.11,a.example.org",
        "02:00:00:00:00:02,set:managed-by-test-more,192.0.2.12",
        "02:00:00:00:00:03,set:managed-by-test-more,192.0.2.13",
    ]
    # Swap two addresses and delete one.
    desired = res(12, 1, "a"), res(11, 2, "b")
    assert run(adapter, *desired).ok
    assert run(adapter, *desired).plan.changes == []
    lines = adapter._read()
    assert lines[: len(FOREIGN)] == FOREIGN
    assert len(lines) == len(FOREIGN) + 2


def test_list(adapter):
    entries = adapter.list(SCOPE)
    found = {(str(r.ip), r.mac[-2:], r.hostname, r.managed) for r in entries}
    assert found == {
        ("192.0.2.99", "63", "manual", False),
        ("192.0.2.60", "61", "", False),
        ("192.0.2.60", "60", "", False),
    }


@pytest.mark.parametrize(
    "bad",
    [
        res(99, 1),
        res(11, 0x63),
        res(77, 1),
        res(11, 0x62),
        res(11, 1, "a,ignore"),
        Reservation("203.0.113.1", "02:00:00:00:00:05"),
    ],
)
def test_add_rejects(adapter, bad):
    with pytest.raises(AdapterError):
        adapter.add(SCOPE, bad)


def test_lines_with_several_addresses_are_not_removed(adapter):
    [entry] = [r for r in adapter.list(SCOPE) if r == res(60, 0x60)]
    with pytest.raises(AdapterError):
        adapter.remove(SCOPE, entry)


def test_all_changes_are_written_at_once(server, options):
    adapter = PiholeAdapter(MARKER, **options)
    if os.environ.get("PIHOLE_URL"):
        pytest.skip("needs the fake server")
    assert run(adapter, *(res(i, i) for i in range(11, 30))).ok
    assert server.writes == 1
    assert server.sessions == set()
    # A failed update that was rolled back does not restart Pi-hole.
    failing = res(11, 11, "a,b"), *(res(i, i) for i in range(12, 30))
    assert run(adapter, *failing).errors
    assert server.writes == 1


def test_change_by_someone_else(adapter, options):
    adapter.add(SCOPE, res(11, 1))
    other = PiholeAdapter(MARKER, **options)
    write(other, FOREIGN[:2])
    other.close()
    with pytest.raises(AdapterError, match="someone else"):
        adapter.commit(SCOPE)
    assert adapter._read() == FOREIGN[:2]


def test_rejected_write(server, options):
    if os.environ.get("PIHOLE_URL"):
        pytest.skip("needs the fake server")
    result = run(PiholeAdapter(MARKER, **options), res(11, 1, "rejected"))
    assert result.applied == []
    assert result.errors == ["Invalid - bad line"]


def test_wrong_password(options):
    with pytest.raises(AdapterError, match="check the password") as caught:
        PiholeAdapter(MARKER, **{**options, "password": "wrong-pw"}).list(SCOPE)
    assert "wrong-pw" not in str(caught.value)


def test_settings(options):
    with pytest.raises(ConfigError, match="subnet as scope name"):
        PiholeAdapter(MARKER, **options).list("lan")
    with pytest.raises(ConfigError):
        PiholeAdapter("---", **options)
    with pytest.raises(ConfigError):
        PiholeAdapter(MARKER, url="pihole.example.com")
