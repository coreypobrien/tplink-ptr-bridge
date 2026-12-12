# SPDX-License-Identifier: GPL-3.0-or-later
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dnslib import DNSRecord, RCODE

from tplink_ptr_bridge import Client, NameConfigurationError, ReverseDNS, client_names, read_pins


SUBNET = IPv4Network("192.0.2.0/24")
FIRST_MAC = "02:00:00:00:00:01"
SECOND_MAC = "02:00:00:00:00:02"
THIRD_MAC = "02:00:00:00:00:03"


class ClientNamesTests(unittest.TestCase):
    def test_normalizes_names_and_keeps_duplicate_labels_distinct(self):
        devices = [
            Client("192.0.2.10", FIRST_MAC, "Speaker"),
            Client("192.0.2.11", SECOND_MAC, "SPEAKER"),
            Client("192.0.2.12", THIRD_MAC, "Caméra #2\n"),
        ]
        records = client_names(devices, [], SUBNET)
        self.assertEqual(records, {
            IPv4Address("192.0.2.10"): "speaker.clients.home.arpa.",
            IPv4Address("192.0.2.11"): "speaker-02.clients.home.arpa.",
            IPv4Address("192.0.2.12"): "camera-2.clients.home.arpa.",
        })

    def test_only_uses_lease_name_for_matching_connected_client(self):
        devices = [
            Client("192.0.2.10", FIRST_MAC, "unknown"),
            Client("192.0.2.11", FIRST_MAC, "new device"),
            Client("192.0.2.12", FIRST_MAC, "one"),
            Client("192.0.2.12", SECOND_MAC, "two"),
            Client("198.51.100.10", FIRST_MAC, "outside the LAN"),
        ]
        leases = [
            Client("192.0.2.10", FIRST_MAC, "Printer"),
            Client("192.0.2.11", SECOND_MAC, "previous device"),
            Client("192.0.2.13", SECOND_MAC, "offline"),
        ]
        self.assertEqual(client_names(devices, leases, SUBNET), {
            IPv4Address("192.0.2.10"): "printer.clients.home.arpa.",
        })

    def test_keeps_the_original_assignment_across_restarts_and_mac_changes(self):
        first = Client("192.0.2.10", FIRST_MAC, "Pixel")
        second = Client("192.0.2.11", SECOND_MAC, "Pixel")
        with TemporaryDirectory() as directory:
            state = Path(directory) / "names.sqlite3"
            initial = client_names([first, second], [], SUBNET, state)
            returned = Client("192.0.2.15", SECOND_MAC, "Renamed Pixel")
            new_mac = Client(first.ipaddr, THIRD_MAC, "Pixel")
            after = client_names([returned, new_mac], [], SUBNET, state)
        self.assertEqual(initial[IPv4Address(second.ipaddr)], "pixel-02.clients.home.arpa.")
        self.assertEqual(after, {
            IPv4Address(new_mac.ipaddr): "pixel-03.clients.home.arpa.",
            IPv4Address(returned.ipaddr): "pixel-02.clients.home.arpa.",
        })

    def test_pinned_name_is_reserved_offline_and_can_be_rebound(self):
        first = Client("192.0.2.10", FIRST_MAC, "Pixel")
        second = Client("192.0.2.11", SECOND_MAC, "example-pixel")
        with TemporaryDirectory() as directory:
            state = Path(directory) / "names.sqlite3"
            config = Path(directory) / "aliases.json"
            config.write_text(f'{{"example-pixel": "{FIRST_MAC}"}}')
            initial = client_names([second], [], SUBNET, state, read_pins(config))
            config.write_text(f'{{"example-pixel": "{SECOND_MAC}"}}')
            rebound = client_names([first, second], [], SUBNET, state, read_pins(config))
            new_mac = Client("192.0.2.12", THIRD_MAC, "example-pixel")
            unpinned = client_names([second, new_mac], [], SUBNET, state)
            config.write_text(f'{{"example-pixel-02": "{THIRD_MAC}"}}')
            with self.assertRaises(NameConfigurationError):
                client_names([new_mac], [], SUBNET, state, read_pins(config))
        self.assertEqual(list(initial.values()), ["example-pixel-02.clients.home.arpa."])
        self.assertEqual(list(rebound.values()), ["pixel.clients.home.arpa.", "example-pixel.clients.home.arpa."])
        self.assertEqual(list(unpinned.values()), ["example-pixel-02.clients.home.arpa.", "example-pixel-03.clients.home.arpa."])

    def test_assigns_a_name_to_active_clients_without_a_hostname(self):
        devices = [
            Client("192.0.2.10", FIRST_MAC, "unknown"),
            Client("192.0.2.11", SECOND_MAC, "offline", active=False),
            Client("192.0.2.12", THIRD_MAC, ""),
            Client("192.0.2.13", THIRD_MAC, "Printer"),
        ]
        self.assertEqual(client_names(devices, [], SUBNET), {
            IPv4Address("192.0.2.10"): "device.clients.home.arpa.",
            IPv4Address("192.0.2.12"): "printer.clients.home.arpa.",
            IPv4Address("192.0.2.13"): "printer.clients.home.arpa.",
        })


class ReverseDNSTests(unittest.TestCase):
    def test_replaces_previous_snapshot_and_bounds_ttl_by_freshness(self):
        ip = IPv4Address("192.0.2.10")
        request = DNSRecord.question(ip.reverse_pointer, "PTR")
        request.header.ad = 1
        resolver = ReverseDNS(SUBNET, max_age=60)
        with patch("tplink_ptr_bridge.monotonic", return_value=100):
            resolver.update({ip: "first.clients.home.arpa."})
        with patch("tplink_ptr_bridge.monotonic", return_value=156):
            response = resolver.resolve(request, None)
            self.assertEqual(str(response.rr[0].rdata), "first.clients.home.arpa.")
            self.assertEqual(response.rr[0].ttl, 4)
            self.assertEqual(response.header.ad, 0)
            resolver.update({})
            self.assertEqual(resolver.resolve(request, None).header.rcode, RCODE.NXDOMAIN)
        with patch("tplink_ptr_bridge.monotonic", return_value=216):
            self.assertEqual(resolver.resolve(request, None).header.rcode, RCODE.SERVFAIL)

    def test_refuses_queries_outside_its_reverse_scope(self):
        resolver = ReverseDNS(SUBNET, max_age=60)
        for question in (
            DNSRecord.question("example.com", "A"),
            DNSRecord.question("10.100.51.198.in-addr.arpa", "PTR"),
            DNSRecord.question("256.2.0.192.in-addr.arpa", "PTR"),
        ):
            with self.subTest(question=question.q):
                reply = resolver.resolve(question, None)
                self.assertEqual(reply.header.rcode, RCODE.REFUSED)
                self.assertEqual(reply.header.aa, 0)


if __name__ == "__main__":
    unittest.main()
