from io import StringIO
from unittest.mock import patch

from dcim.models import MACAddress
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from ipam.models import IPAddress, Prefix
from netbox_dhcp.models import DHCPServer, HostReservation, Subnet

from netbox_dhcp_bridge.settings import parse_settings
from netbox_dhcp_bridge.source import load_reservations
from netbox_dhcp_bridge.sync.adapters.memory import MemoryAdapter
from netbox_dhcp_bridge.sync.errors import BridgeError
from netbox_dhcp_bridge.sync.reservation import Reservation


def config(dry_run=False, name="dhcp1"):
    server = {"type": "memory", "scopes": {"192.0.2.0/24": "lan"}, "dry_run": dry_run}
    return {"netbox_dhcp_bridge": {"servers": {name: server}}}


def res(ip, name="", managed=True):
    return Reservation(f"192.0.2.{ip}", f"02:00:00:00:00:{ip:02x}", name, managed)


class SyncTest(TestCase):
    def setUp(self):
        self.server = DHCPServer.objects.create(name="dhcp1")
        self.subnet = self.make_subnet("lan", "192.0.2.0/24", 1)
        self.adapter = MemoryAdapter()
        patcher = patch(
            "netbox_dhcp_bridge.runner.create_adapter", return_value=self.adapter
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_subnet(self, name, prefix, subnet_id):
        return Subnet.objects.create(
            name=name,
            subnet_id=subnet_id,
            dhcp_server=self.server,
            prefix=Prefix.objects.create(prefix=prefix),
        )

    def reserve(self, ip, **kwargs):
        values = {
            "name": f"host{ip}",
            "hostname": f"host{ip}",
            "subnet": self.subnet,
            "ipv4_address": IPAddress.objects.create(address=f"192.0.2.{ip}/24"),
            "hw_address": MACAddress.objects.create(
                mac_address=f"02:00:00:00:00:{ip:02x}"
            ),
        }
        return HostReservation.objects.create(**{**values, **kwargs})

    def sync(self, *args, settings=None):
        out = StringIO()
        with override_settings(PLUGINS_CONFIG=settings or config()):
            call_command("dhcp_bridge_sync", *args, stdout=out, stderr=out)
        return out.getvalue()

    def load(self):
        return load_reservations(
            parse_settings(config()["netbox_dhcp_bridge"])["dhcp1"]
        )

    def test_dry_run_unless_both_switches_are_set(self):
        self.reserve(1)
        self.assertIn("create 192.0.2.1", self.sync())
        with self.assertRaises(CommandError):
            self.sync("--apply", settings=config(dry_run=True))
        self.assertEqual(self.adapter.list("lan"), [])
        self.sync("--apply")
        self.assertEqual(self.adapter.list("lan"), [res(1, "host1")])

    def test_adopt(self):
        self.reserve(1)
        self.adapter.scopes["lan"] = [res(1, "host1", False), res(9, "x", False)]
        self.assertIn("1 adoptable", self.sync("--apply"))
        self.assertFalse(any(r.managed for r in self.adapter.list("lan")))
        self.sync("--apply", "--adopt")
        state = {(r.ip.packed[3], r.managed) for r in self.adapter.list("lan")}
        self.assertEqual(state, {(1, True), (9, False)})

    def test_deleted_mac_or_address_keeps_the_entry(self):
        entries = [self.reserve(1), self.reserve(2), self.reserve(3)]
        self.sync("--apply")
        entries[0].hw_address.delete()
        entries[1].ipv4_address.delete()
        with self.assertRaises(CommandError):
            self.sync("--apply")
        self.assertEqual(len(self.adapter.list("lan")), 3)

    def test_deleted_reservation_is_removed(self):
        self.reserve(1)
        self.reserve(2).delete()
        self.adapter.scopes["lan"] = [res(1, "host1"), res(2, "host2")]
        self.sync("--apply")
        self.assertEqual(self.adapter.list("lan"), [res(1, "host1")])

    def test_reservation_at_server_level_and_other_subnets(self):
        self.reserve(1, subnet=None, dhcp_server=self.server)
        other = self.make_subnet("other", "198.51.100.0/24", 2)
        address = IPAddress.objects.create(address="198.51.100.5/24")
        self.reserve(5, subnet=other, ipv4_address=address)
        source = self.load()
        (scope,) = source.scopes.values()
        self.assertEqual(scope.reservations, [res(1, "host1")])
        self.assertEqual(len(source.problems), 1)

    def test_address_outside_its_subnet_stops_the_scope(self):
        self.reserve(1)
        address = IPAddress.objects.create(address="198.51.100.5/24")
        self.reserve(2, ipv4_address=address)
        with self.assertRaises(CommandError):
            self.sync("--apply")
        self.assertEqual(self.adapter.list("lan"), [])

    def test_unknown_or_inactive_server(self):
        with self.assertRaises(CommandError):
            self.sync(settings=config(name="typo"))
        DHCPServer.objects.update(status="inactive")
        with self.assertRaises(BridgeError):
            self.load()
