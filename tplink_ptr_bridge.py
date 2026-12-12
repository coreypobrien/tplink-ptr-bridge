# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish LAN IPv4 reverse-DNS names from a TP-Link client list."""

import argparse
from collections import defaultdict
from contextlib import closing, ExitStack
from dataclasses import dataclass
from getpass import getpass
from ipaddress import IPv4Address, IPv4Network
from itertools import count
import json
from pathlib import Path
import re
import signal
import sqlite3
import sys
from threading import Event
from time import monotonic
import unicodedata

from dnslib import CLASS, PTR, QTYPE, RCODE, RR
from dnslib.server import BaseResolver, DNSLogger, DNSServer
from requests.exceptions import RequestException
from tplinkrouterc6u import TplinkRouterProvider
from tplinkrouterc6u.common.exception import AuthorizeError, ClientException
from tplinkrouterc6u.discovery import DetectionError


@dataclass(frozen=True)
class Client:
    ipaddr: str
    macaddr: str
    hostname: str | None = None
    active: bool = True


class NameConfigurationError(ValueError):
    pass


def dns_label(name):
    ascii_name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore")
    label = re.sub(r"[^a-z0-9]+", "-", ascii_name.decode().lower()).strip("-")
    if label in {"unknown", "none", "null", "n-a"}:
        return ""
    return label[:63].rstrip("-")


def normalize_mac(value):
    mac = re.sub(r"[:-]", "", value or "").lower()
    if re.fullmatch(r"[0-9a-f]{12}", mac) and mac != "0" * 12 and not int(mac[1], 16) & 1:
        return mac
    return None


def read_pins(path):
    """Read operator-assigned DNS labels, indexed by canonical MAC address."""
    try:
        entries = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise NameConfigurationError(f"Invalid alias file {path}: {error.msg}") from error
    if not isinstance(entries, dict):
        raise NameConfigurationError("The alias file must be a JSON object mapping labels to MAC addresses.")
    pins = {}
    for label, value in entries.items():
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label):
            raise NameConfigurationError(f"Invalid pinned DNS label: {label!r}")
        mac = normalize_mac(value) if isinstance(value, str) else None
        if not mac or mac in pins:
            raise NameConfigurationError(f"Expected a valid, unique MAC for pinned label {label!r}.")
        pins[mac] = label
    return pins


def group_clients(clients, subnet):
    """Group in-scope addresses by MAC so we can detect conflicting ownership."""
    by_ip = defaultdict(dict)
    for client in clients:
        try:
            address = IPv4Address(client.ipaddr)
        except ValueError:
            continue
        if address not in subnet or address in (subnet.network_address, subnet.broadcast_address):
            continue
        mac = normalize_mac(client.macaddr)
        if not mac:
            continue
        label = dns_label(client.hostname)
        if label or mac not in by_ip[address]:
            by_ip[address][mac] = label
    return by_ip


def automatic_label(db, mac, base):
    existing = db.execute("SELECT label FROM names WHERE mac = ?", (mac,)).fetchone()
    if existing:
        return existing[0]
    for number in count(1):
        suffix = f"-{number:02}" if number > 1 else ""
        label = base[:63 - len(suffix)].rstrip("-") + suffix
        inserted = db.execute(
            "INSERT INTO names (label, mac) VALUES (?, ?) ON CONFLICT(label) DO NOTHING",
            (label, mac),
        )
        if inserted.rowcount:
            return label


def client_names(devices, leases, subnet, database=":memory:", pins=None):
    online = group_clients((device for device in devices if getattr(device, "active", True)), subnet)
    leased = group_clients(leases, subnet)
    candidates = {}
    preferred_names = {}
    for address, current in sorted(online.items()):
        if len(current) != 1:
            continue
        mac, label = next(iter(current.items()))
        lease = leased.get(address, {})
        if lease.keys() - {mac}:
            continue
        candidates[address] = mac
        preferred = label or lease.get(mac)
        if preferred:
            preferred_names.setdefault(mac, preferred)

    pins = pins or {}
    result = {}
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # A NULL MAC reserves a pinned label permanently. The alias file holds its current owner.
        db.execute("CREATE TABLE IF NOT EXISTS names (label TEXT PRIMARY KEY NOT NULL, mac TEXT UNIQUE)")
        for mac, label in pins.items():
            owner = db.execute("SELECT mac FROM names WHERE label = ?", (label,)).fetchone()
            if owner and owner[0] not in (None, mac):
                raise NameConfigurationError(f"Pinned label {label!r} already belongs to another client. Choose a new label.")
            db.execute(
                "INSERT INTO names (label) VALUES (?) "
                "ON CONFLICT(label) DO UPDATE SET mac = NULL WHERE names.mac IS NOT NULL",
                (label,),
            )
        for address, mac in candidates.items():
            label = pins.get(mac) or automatic_label(db, mac, preferred_names.get(mac, "device"))
            result[address] = f"{label}.clients.home.arpa."
    return result


def read_router(router_url, password):
    router = TplinkRouterProvider.get_client_safe(router_url, password, timeout=5)
    try:
        devices = router.get_status().devices
        try:
            leases = router.get_ipv4_dhcp_leases()
        except AuthorizeError:
            raise
        except (ClientException, NotImplementedError) as error:
            print(f"DHCP lease list unavailable ({type(error).__name__}); using connected clients.", file=sys.stderr)
            leases = []
        return devices, leases
    finally:
        router.logout()


class ReverseDNS(BaseResolver):
    def __init__(self, subnet, max_age):
        self.subnet = subnet
        self.max_age = max_age
        self.snapshot = (0, {})

    def update(self, names):
        self.snapshot = (monotonic() + self.max_age, names)

    def resolve(self, request, handler):
        reply = request.reply(ra=0, aa=0)
        reply.header.ad = 0
        reply.header.rcode = RCODE.REFUSED
        question = request.q
        labels = str(question.qname).lower().removesuffix(".").split(".")
        if (request.header.qr or request.header.opcode or len(request.questions) != 1
                or question.qclass != CLASS.IN or question.qtype != QTYPE.PTR
                or len(labels) != 6 or labels[4:] != ["in-addr", "arpa"]):
            return reply
        try:
            address = IPv4Address(".".join(reversed(labels[:4])))
        except ValueError:
            return reply
        if address not in self.subnet:
            return reply

        deadline, names = self.snapshot
        remaining = deadline - monotonic()
        name = names.get(address)
        if remaining <= 0:
            reply.header.rcode = RCODE.SERVFAIL
        else:
            reply.header.aa = 1
            reply.header.rcode = RCODE.NXDOMAIN
            if name:
                reply.header.rcode = RCODE.NOERROR
                reply.add_answer(RR(question.qname, QTYPE.PTR, ttl=min(30, int(remaining)), rdata=PTR(name)))
        return reply


def serve(load, subnet, port, interval):
    resolver = ReverseDNS(subnet, max_age=2 * interval)
    resolver.update(load())
    stopped = Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    try:
        logger = DNSLogger(log="error", prefix=False)
        with ExitStack() as stack:
            for tcp in (False, True):
                server = DNSServer(resolver, address="127.0.0.1", port=port, tcp=tcp, logger=logger)
                stack.callback(server.server.server_close)
                server.start_thread()
                stack.callback(server.stop)
            print(f"Serving {subnet} PTR records on 127.0.0.1:{port}", file=sys.stderr)
            while not stopped.wait(interval):
                try:
                    names = load()
                except AuthorizeError:
                    raise
                except (RequestException, ClientException) as error:
                    print(f"Router poll failed ({type(error).__name__}); retaining only fresh results.", file=sys.stderr)
                else:
                    resolver.update(names)
    finally:
        signal.signal(signal.SIGTERM, previous_handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--router", help="Router's local management URL")
    source.add_argument("--snapshot", type=Path, help="Read a JSON snapshot instead of logging in")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--discover", action="store_true", help="Identify the router protocol without signing in")
    action.add_argument("--serve", action="store_true", help="Poll and serve IPv4 PTR over loopback")
    parser.add_argument("--password-file", type=Path, help="Read the router's local admin password from this file")
    parser.add_argument("--aliases", type=Path, help="Read pinned DNS labels and MAC addresses from a JSON file")
    parser.add_argument("--state-file", type=Path, default=Path("state/names.sqlite3"),
                        help="Store hostname assignments here (default: state/names.sqlite3)")
    parser.add_argument("--subnet", type=IPv4Network, help="Serve only addresses in this IPv4 LAN")
    parser.add_argument("--port", type=int, default=5055)
    parser.add_argument("--interval", type=int, default=120, help="Seconds between polls in server mode")
    args = parser.parse_args()

    if args.discover:
        if not args.router:
            parser.error("--discover requires --router")
        result = TplinkRouterProvider.discover(args.router, timeout=5)
        print(f"{result.client_name or 'Unknown protocol'} ({result.confidence}): {result.evidence}")
        return 0 if result.client_name else 1
    if not args.subnet:
        parser.error("--subnet is required to preview or serve records")
    if not 1 <= args.port <= 65535 or args.interval <= 0:
        parser.error("--port must be 1–65535 and --interval must be positive")

    if args.router:
        if args.password_file:
            password = args.password_file.read_text().rstrip("\r\n")
        elif sys.stdin.isatty():
            password = getpass("TP-Link local admin password: ")
        else:
            parser.error("--password-file is required when run without a terminal")
        if not password:
            parser.error("the router password is empty")

    pins = read_pins(args.aliases) if args.aliases else {}
    args.state_file.parent.mkdir(parents=True, exist_ok=True)

    def load():
        if args.router:
            devices, leases = read_router(args.router, password)
        else:
            snapshot = json.loads(args.snapshot.read_text())
            devices = [Client(**row) for row in snapshot["devices"]]
            leases = [Client(**row) for row in snapshot.get("leases", [])]
        names = client_names(devices, leases, args.subnet, args.state_file, pins)
        print(f"{len(devices)} connected clients, {len(leases)} DHCP leases, {len(names)} PTR records", file=sys.stderr)
        return names

    if args.serve:
        serve(load, args.subnet, args.port, args.interval)
    else:
        for address, name in load().items():
            print(f"{address}\t{name}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except AuthorizeError:
        sys.exit("TP-Link login failed. Check the local admin password and whether the router has another session open.")
    except (DetectionError, RequestException, ClientException) as error:
        sys.exit(f"TP-Link read failed ({type(error).__name__}). Check the router URL and run --discover.")
    except NameConfigurationError as error:
        sys.exit(str(error))
    except sqlite3.Error as error:
        sys.exit(f"Could not use the hostname state file: {error}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"Client sync failed ({type(error).__name__}). Check the input file or listen port.")
