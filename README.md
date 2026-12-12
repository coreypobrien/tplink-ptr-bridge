# tplink-ptr-bridge

Serve reverse DNS (IPv4 PTR) for clients reported by a TP-Link router. The bridge reads the router's connected-client list and uses a matching DHCP lease name when the client list has no name. It publishes stable names under `clients.home.arpa`.

The bridge listens on loopback and serves PTR requests for one configured IPv4 subnet. A DNS resolver that shares the bridge's loopback interface can forward reverse lookups for that subnet to the bridge.

## Quick start without a router

From the checkout, create a Python 3.10 or newer virtual environment and install the dependencies.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Start the bridge with the synthetic [example snapshot](examples/snapshot.json). The example uses a separate hostname database from the live router configuration.

```bash
.venv/bin/python -m tplink_ptr_bridge \
  --snapshot examples/snapshot.json --subnet 192.0.2.0/24 \
  --state-file state/example-names.sqlite3 --serve
```

In another terminal, query the example printer. Press `Ctrl+C` in the first terminal when you're done.

```console
$ dig @127.0.0.1 -p 5055 -x 192.0.2.10 +short
workshop-printer.clients.home.arpa.
```

## Connect to a router

Replace the example router address, subnet, and client IP below with values from your network.

Preview the records for your router and subnet. The default is a one-time read followed by a list of IPs and names.

```bash
.venv/bin/python -m tplink_ptr_bridge \
  --router http://192.0.2.1 --subnet 192.0.2.0/24
```

Enter the router's local administrator password when prompted. For noninteractive use, pass `--password-file /path/to/local-password`. `--discover` checks whether the router uses a supported protocol without logging in. Some TP-Link routers end an existing browser admin session when the bridge logs in. The Archer BE550 Pro v2.0 with firmware 1.3.8 was tested with live client and DHCP lease data.

Add `--serve` to serve IPv4 PTR records over UDP and TCP on `127.0.0.1:5055`. Each successful poll replaces the record set. A snapshot expires after two poll intervals. Set `--interval` to change the default two-minute interval or `--port` to change the DNS port.

```bash
.venv/bin/python -m tplink_ptr_bridge \
  --router http://192.0.2.1 --subnet 192.0.2.0/24 --serve
```

From another terminal, query an IP on your network.

```bash
dig @127.0.0.1 -p 5055 -x 192.0.2.10 +short
```

If your workstation cannot reach the router management page directly, open a local SSH forward through a host that can reach it and use `--router http://127.0.0.1:18080`. Replace `lan-host.example` with your SSH host.

```bash
ssh -N -L 127.0.0.1:18080:192.0.2.1:80 lan-host.example
```

## Run with Docker on Pi-hole

GitHub Actions publishes `latest` and `sha-<full-commit-sha>` tags to `ghcr.io/coreypobrien/tplink-ptr-bridge` after tests pass on `main`. The image supports `linux/arm/v7` (32-bit Raspberry Pi OS on ARMv7), `linux/arm64`, and `linux/amd64`. Docker selects the matching variant automatically. For a private package, sign in to `ghcr.io` with an account that has package read access. [GitHub Container registry documentation](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)

On a Linux host running Pi-hole, use host networking so Pi-hole can reach the bridge at `127.0.0.1:5055`. The same setup works when the Pi-hole container also uses host networking. If Pi-hole runs in its own container network namespace, use `--network container:pihole` in place of `--network host`, replacing `pihole` with its container name. [Docker networking documentation](https://docs.docker.com/engine/network/drivers/host/)

Save the router password in `secrets/router-password` and restrict the file to your account. The example runs as your UID and GID so it can read that file and write the persistent name database. Replace `192.0.2.1` and `192.0.2.0/24` with your router address and LAN subnet.

```bash
mkdir -p state
chmod 600 secrets/router-password
docker run -d --name tplink-ptr-bridge --restart unless-stopped \
  --network host --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD/state,target=/data" \
  --mount "type=bind,source=$PWD/secrets/router-password,target=/run/secrets/router-password,readonly" \
  ghcr.io/coreypobrien/tplink-ptr-bridge:latest \
  --router http://192.0.2.1 --subnet 192.0.2.0/24 --serve \
  --password-file /run/secrets/router-password --state-file /data/names.sqlite3
```

In Pi-hole v6, add `true,192.0.2.0/24,127.0.0.1#5055` to `dns.revServers`, or set `FTLCONF_dns_revServers` if you configure Pi-hole with Docker environment variables. Use the same subnet as the bridge. To verify forwarding, query Pi-hole on port 53 for an active client's IP. [Pi-hole reverse server configuration](https://docs.pi-hole.net/ftldns/configfile/#revservers)

```bash
dig @127.0.0.1 -x 192.0.2.10 +short
```

If Pi-hole uses its own container network namespace, query its published DNS address instead. To build from the checkout, run `docker build -t tplink-ptr-bridge .` and use `tplink-ptr-bridge` as the image name.

## Stable client names

The bridge assigns each observed MAC one name and stores it in `state/names.sqlite3` by default. The first client assigned `pixel` keeps it. Later clients claiming the same name get `pixel-02`, `pixel-03`, and so on. A connected client without a usable hostname gets a `device` name with the same suffix rules. An assignment survives IP changes, devices going offline, and process restarts. The bridge publishes records for active clients with clear IP ownership.

Use `--state-file /data/names.sqlite3` with a persistent Docker volume mounted at `/data`. Use that same file for previews and serving on the same network, and back it up if other services depend on the assigned names. The initial run can assign different names to clients that previously had a MAC suffix.

Use `--aliases state/aliases.json` to choose a fixed hostname for a client. Each entry maps a lowercase DNS label to the MAC the router sees, which can be the phone's private Wi-Fi MAC. Keep actual aliases, router snapshots, and client reports in the ignored `state/` directory, and keep the router password file in `secrets/` or outside the checkout.

```json
{
  "example-pixel": "02:00:00:00:00:02"
}
```

The example pins `example-pixel.clients.home.arpa`. The bridge reads the alias file at startup and reserves pinned labels even while the device is offline. If a phone rotates its MAC, confirm the new address, update the entry, and restart the bridge to move the pinned name. A previously assigned automatic name can become a pinned name for its current owner. A pinned name stays reserved for explicit use even if its entry is removed.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## License

Licensed under the GNU General Public License, version 3 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE).
