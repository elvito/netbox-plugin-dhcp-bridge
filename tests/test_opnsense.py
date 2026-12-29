"""The fake server follows the source code of OPNsense, not a real installation."""

from ipaddress import IPv4Network
from uuid import uuid4

import pytest
from fake import serve
from requests.auth import _basic_auth_str

from netbox_dhcp_bridge.sync.adapters.opnsense import (
    OPNsenseDnsmasqAdapter,
    OPNsenseKeaAdapter,
)
from netbox_dhcp_bridge.sync.core import sync_scope
from netbox_dhcp_bridge.sync.errors import AdapterError, ConfigError
from netbox_dhcp_bridge.sync.reservation import Reservation

SCOPE = "192.0.2.0/24"
MARKER = "Managed by test"


def res(ip, mac, name=""):
    return Reservation(f"192.0.2.{ip}", f"02:00:00:00:00:{mac:02x}", name)


class FakeOPNsense:
    rows: list
    status = "ok"
    reconfigures = 0

    def __init__(self, rows):
        self.rows = [{"uuid": str(uuid4()), **row} for row in rows]

    def __call__(self, method, path, headers, data):
        if headers["Authorization"] != _basic_auth_str("key", "secret"):
            return 401, {"status": 401, "message": "Authentication Failed"}
        assert method == "POST"
        path = path.removeprefix("/api/")
        if path == self.reconfigure:
            self.reconfigures += 1
            return 200, {"status": self.status}
        if path == self.search:
            return 200, {"rows": self.rows, "rowCount": -1, "total": len(self.rows)}
        if path == self.create:
            [(name, row)] = data.items()
            assert name == self.item
            ip = row.get("ip") or row.get("ip_address")
            if ip.endswith(".66"):
                return 200, {"result": "failed", "validations": {"x.ip": "rejected"}}
            row = {"uuid": str(uuid4()), **row}
            self.rows.append(row)
            return 200, {"result": "saved", "uuid": row["uuid"]}
        if path.startswith(self.delete + "/"):
            count = len(self.rows)
            self.rows = [r for r in self.rows if not path.endswith(r["uuid"])]
            deleted = len(self.rows) < count
            return 200, {"result": "deleted" if deleted else "not found"}
        return self.more(path)

    def more(self, path):
        return 404, {"errorMessage": "Endpoint not found"}


class FakeDnsmasq(FakeOPNsense):
    item = "host"
    search = "dnsmasq/settings/search_host"
    create = "dnsmasq/settings/add_host"
    delete = "dnsmasq/settings/del_host"
    reconfigure = "dnsmasq/service/reconfigure"

    def __init__(self):
        super().__init__(
            [
                {
                    "host": "manual",
                    "domain": "example.org",
                    "ip": "192.0.2.99,2001:db8::1",
                    "hwaddr": "02:00:00:00:00:63",
                    "descr": "by hand",
                },
                {"host": "dns-only", "domain": "", "ip": "192.0.2.98", "hwaddr": ""},
                {"host": "o", "ip": "198.51.100.5", "hwaddr": "02:00:00:00:00:01"},
            ]
        )


class FakeKea(FakeOPNsense):
    item = "reservation"
    search = "kea/dhcpv4/search_reservation"
    create = "kea/dhcpv4/add_reservation"
    delete = "kea/dhcpv4/del_reservation"
    reconfigure = "kea/service/reconfigure"

    def __init__(self):
        super().__init__(
            [
                {
                    "ip_address": "192.0.2.99",
                    "hw_address": "02:00:00:00:00:63",
                    "hostname": "manual.example.org",
                    "description": "by hand",
                },
                {"ip_address": "192.0.2.98", "hw_address": "", "client_id": "01:02"},
                {"ip_address": "198.51.100.5", "hw_address": "02:00:00:00:00:01"},
            ]
        )

    def more(self, path):
        assert path == "kea/dhcpv4/search_subnet"
        rows = [
            {"uuid": "net1", "subnet": "198.51.100.0/24"},
            {"uuid": "net2", "subnet": SCOPE},
        ]
        return 200, {"rows": rows, "total": 2}


@pytest.fixture(params=["dnsmasq", "kea"])
def setup(request, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    if request.param == "dnsmasq":
        server, class_ = FakeDnsmasq(), OPNsenseDnsmasqAdapter
    else:
        server, class_ = FakeKea(), OPNsenseKeaAdapter
    with serve(server) as url:
        yield server, class_(MARKER, url=url, key="key", secret="secret")


def run(adapter, *desired):
    return sync_scope(adapter, SCOPE, IPv4Network(SCOPE), desired, dry_run=False)


def test_full_sync(setup):
    server, adapter = setup
    foreign = list(server.rows)
    assert run(adapter, res(11, 1, "a.b.example.org"), res(12, 2), res(13, 3)).ok
    assert server.reconfigures == 1
    # Swap two addresses and delete one.
    desired = res(12, 1, "a.b.example.org"), res(11, 2, "b")
    assert run(adapter, *desired).ok
    assert run(adapter, *desired).plan.changes == []
    assert server.reconfigures == 2
    assert server.rows[:3] == foreign
    assert set(adapter.list(SCOPE)) == {*desired, res(99, 0x63, "manual.example.org")}
    assert not adapter.list(SCOPE)[0].managed


def test_fields(setup):
    server, adapter = setup
    adapter.add(SCOPE, res(11, 1, "a.b.example.org"))
    row = {k: v for k, v in server.rows[-1].items() if k != "uuid"}
    if server.item == "host":
        assert row == {
            "host": "a",
            "domain": "b.example.org",
            "ip": "192.0.2.11",
            "hwaddr": "02:00:00:00:00:01",
            "descr": MARKER,
        }
    else:
        assert row == {
            "subnet": "net2",
            "ip_address": "192.0.2.11",
            "hw_address": "02:00:00:00:00:01",
            "hostname": "a.b.example.org",
            "description": MARKER,
        }


def test_rejected_update_is_rolled_back(setup):
    server, adapter = setup
    assert run(adapter, res(11, 1, "a")).ok
    result = run(adapter, res(66, 1, "a"))
    assert "rejected" in result.errors[0]
    assert res(11, 1, "a") in adapter.list(SCOPE)


def test_failed_reconfigure(setup):
    server, adapter = setup
    server.status = "failed"
    result = run(adapter, res(11, 1))
    assert result.applied == []
    assert "Press Apply" in result.errors[0]


@pytest.mark.parametrize("bad", [res(99, 1), res(11, 0x63), res(11, 1, "a b")])
def test_add_rejects(setup, bad):
    _, adapter = setup
    with pytest.raises(AdapterError):
        adapter.add(SCOPE, bad)


def test_foreign_entries_are_not_removed(setup):
    server, adapter = setup
    with pytest.raises(AdapterError):
        adapter.remove(SCOPE, res(99, 0x63, "manual.example.org"))
    assert len(server.rows) == 3


def test_combined_entries_are_not_removed(setup):
    server, adapter = setup
    if server.item != "host":
        pytest.skip("Kea has one address per entry")
    with pytest.raises(AdapterError, match="larger entry"):
        adapter.remove(SCOPE, adapter.list(SCOPE)[0])
    assert len(server.rows) == 3


def test_unknown_subnet():
    with serve(FakeKea()) as url:
        adapter = OPNsenseKeaAdapter(MARKER, url=url, key="key", secret="secret")
        new = Reservation("203.0.113.5", "02:00:00:00:00:05")
        with pytest.raises(AdapterError, match="no subnet"):
            adapter.add("203.0.113.0/24", new)


def test_access_and_settings(setup):
    _, adapter = setup
    options = {"url": adapter._url, "key": "key", "secret": "wrong-one"}
    with pytest.raises(AdapterError, match="denied") as caught:
        type(adapter)(MARKER, **options).list(SCOPE)
    assert "wrong-one" not in str(caught.value)
    with pytest.raises(ConfigError, match="subnet as scope name"):
        adapter.list("lan")
    with pytest.raises(ConfigError):
        type(adapter)(MARKER, **{**options, "secret": ""})
