# mDNS / DNS-SD discovery

`tesmartctl listen --http` can advertise itself on the LAN with **multicast DNS** (Bonjour / Avahi) so other machines find **host and port** without typing them. Clients use the same records via `tesmartctl discover` and `--via auto`.

This discovers the **HTTP listener** (the computer running `tesmartctl`), not the TESmart switch’s factory TCP port (`192.168.1.10:5000`). The switch hardware does not speak mDNS.

## Install

```bash
pip install 'tesmartctl[mdns]'   # or: pip install zeroconf
```

Without `zeroconf`, the listener still serves HTTP; it just does not advertise. `--via auto` / `discover` will fail until the extra is installed.

## Advertise (server)

On the server, run `tesmartctl install` first, then `tesmartctl quickstart`. Install asks whether to advertise, saves the listen address and mDNS name, and quickstart starts the listener with those options.

The same advertisement, written out, binds a LAN-reachable address and leaves mDNS on (the default for non-loopback binds):

```bash
tesmartctl listen --http 0.0.0.0:8080 --panel
tesmartctl listen --http 0.0.0.0:8080 --panel --mdns-name OfficeHDMI
tesmartctl listen --http 0.0.0.0:8080 --no-mdns    # HTTP only, no advertisement
tesmartctl listen --http 0.0.0.0:8080 --mdns        # require zeroconf or exit
```

| Flag | Effect |
| --- | --- |
| (default) | Advertise when the bind is not loopback and `zeroconf` is present |
| `--mdns` | Require advertisement (error if `zeroconf` is missing) |
| `--no-mdns` | Never advertise |
| `--mdns-name NAME` | DNS-SD instance name (default: this computer’s hostname). For a mesh listener use `--mesh-instance-name` |

A loopback-only bind (`--http 8080` → `127.0.0.1`) does **not** advertise by default: other hosts could not use the published addresses anyway.

### What is published

| Field | Value |
| --- | --- |
| Service type | `_wbevan-tesmart._tcp.local.` (namespaced under **wbevan.com**; DNS-SD service names are ≤15 characters) |
| Instance | `--mdns-name`, or the machine hostname |
| Port | The HTTP listen port |
| TXT | `path=/`, `version=…`, `panel=0\|1`, `inputs=8\|16`, `proto=http`, `domain=wbevan.com` |

On startup the listener prints a one-line summary and points at `tesmartctl discover`.

## Discover (client) — preferred on every OS

`tesmartctl discover` and `--via auto` use the same `zeroconf` stack on **macOS, Linux, and Windows**. Prefer these over OS-specific browse tools:

```bash
tesmartctl discover
tesmartctl discover --mdns-name OfficeHDMI
tesmartctl discover --mdns-name OfficeHDMI --save   # write TESMART_VIA (+ name) to the env file
tesmartctl --json discover
```

Human output is split into **MESH** (group name, then `proxy` / `client` instance peers) and **STANDALONE** (listeners without mesh). Color is used when stdout is a TTY (honors `NO_COLOR` / `FORCE_COLOR`). A standalone that advertises the same `switch=` as a mesh group is flagged with a warning. Pin the group name for HA clients, or an instance name to stay sticky.

Talk through a discovered (or remembered) listener (same commands on macOS, Linux, and Windows):

```bash
tesmartctl --via auto status
tesmartctl --via auto --mdns-name OfficeHDMI input 3
tesmartctl --via auto next
tesmartctl --via auto peek 2
tesmartctl --via auto enable 4
tesmartctl --via auto disable Office
tesmartctl --via auto banner "Door unlocked"
tesmartctl --via auto kit --fresh
tesmartctl --via auto kit --mdns-name OfficeHDMI
tesmartctl --via auto kit --mesh-group-name OfficeHDMI-mesh   # follow the mesh group, whichever host is proxy
```

`--mdns-name` and `--mesh-group-name` are the same client flag. Use an instance name to stay on one host, or a group name to follow whichever host is proxy. Giving both with different names is an error. Supported `--via` commands: `status`, `input`, `rotate`, `next`, `previous`, `peek`, `banner`, `kit`.

Direct switch commands (`net`, `raw`, `monitor`, `buzzer`, `led`, `autodetect`, `cycle run`, …) still use `--host` / the env file / RS232. They do not go through mDNS.

### How `--via auto` picks a listener

1. `--mdns-name` or `--mesh-group-name` on the command line (same flag)
2. Else a saved client connection: `TESMART_CLIENT_MDNS_NAME`, then `TESMART_CLIENT_VIA` when it still matches a live service
3. When this computer has no client connection, `TESMART_MDNS_NAME`, then `TESMART_VIA`
4. Else the only service on the LAN
5. If several remain, error — pass `--mdns-name` (or `--mesh-group-name` for a mesh group)

With **mesh** enabled, the proxy also advertises a shared **group name** (default `{instance}-mesh`, built from the first proxy's instance name). Pin the group name for clients that should follow reelection; pin an **instance name** to stay sticky to one host. See [mesh.md](mesh.md#names-instance-name-vs-group-name).

A client install writes `TESMART_CLIENT_VIA` and `TESMART_CLIENT_MDNS_NAME` and leaves the server listener settings as they are. A successful `--via auto` (and `discover --save`) updates those client keys when a client connection is already saved. With no client connection, it stores `TESMART_VIA` and `TESMART_MDNS_NAME`.

## Optional OS browse tools

These are only for manual debugging. They are **not** required once `tesmartctl[mdns]` is installed — prefer `tesmartctl discover` above.

### macOS — `dns-sd`

`dns-sd` ships with **macOS** (Apple’s Bonjour / mDNSResponder CLI). It is not a portable Unix utility.

```bash
dns-sd -B _wbevan-tesmart._tcp local.                 # browse (Ctrl-C to stop)
dns-sd -L "OfficeHDMI" _wbevan-tesmart._tcp local.  # resolve host, port, TXT
dns-sd -G v4 Waynes-Mac-Mini.local.                   # hostname → IPv4
```

`dns-sd -L` waits until that **exact** instance name appears; if it hangs, run `-B` first and use the name you see (not a docs example).

### Linux — `avahi-browse`

On most distributions, install Avahi utilities (package name varies: `avahi-utils`, `avahi-tools`, …):

```bash
avahi-browse -r _wbevan-tesmart._tcp
# or terminate after one pass:
avahi-browse -rt _wbevan-tesmart._tcp
```

### Windows

Windows has no built-in equivalent to `dns-sd` / `avahi-browse` in a stock install. Options:

- Use **`tesmartctl discover`** (recommended)
- Or install Apple’s **Bonjour Print Services for Windows**, which provides a `dns-sd.exe` with similar `-B` / `-L` flags

Then open the HTTP API with whatever host/port you resolved:

```bash
curl http://Waynes-Mac-Mini.local.:8080/version
curl http://192.168.1.20:8080/input
```

## Limitations

| Limitation | What it means |
| --- | --- |
| Multicast required | Guest Wi‑Fi, client isolation, some mesh / VLAN / IoT SSIDs, and corporate firewalls often **block** mDNS. Browse stays empty even though HTTP works if you type the IP. With `--mesh`, a listener that cannot browse the proxy's advertisements cannot join an existing group; see [mesh.md](mesh.md#build-a-mesh-step-by-step). |
| Same L2 / multicast domain | Discovery is link-local. It will not cross routers unless your network deliberately forwards mDNS (uncommon). |
| VPN / tunnel interfaces | A VPN can make the **default route** (and some published IPs) the tunnel, so clients try a VPN address instead of the LAN. Advertising skips common tunnel NICs (`utun`, `tun`, `wg`, Tailscale, …) and prefers RFC1918 LAN addresses over CGNAT (`100.64/10`). Startup prints the published `addrs=…`. If a bad IP was saved, clear it with `discover --save` or `--via http://LAN-IP:PORT`. Binding HTTP to a specific LAN IP (`--http 172.16.0.131:8080`) also pins that address. |
| No route to host | The kit process got `EHOSTUNREACH` for the host it dialed. A typed `tesmartctl kit http://HOST:PORT` or `--via http://HOST:PORT kit` uses that host and port as given; mDNS is not involved. Ping and a browser can still work: the browser is allowed on the LAN, and this process is not. The kit then retries that same host from each non-tunnel local address, in case the default route is a VPN. On macOS, allow **TESmart Kit** in System Settings → Privacy & Security → Local Network, then relaunch. The kit app's executable stays inside the bundle and loads the installed Python, so the permission belongs to TESmart Kit. `tesmartctl --debug --via http://HOST:PORT kit` prints each attempt. Add `--netdebug` to also print this machine's interfaces (tunnel NICs marked skip), the default-route source address, and the saved switch host, `TESMART_VIA`, and `TESMART_MDNS_NAME`. |
| Optional dependency | Core `tesmartctl` stays stdlib-only. Advertising and `--via auto` need `pip install 'tesmartctl[mdns]'`. |
| Loopback bind | `--http 8080` on `127.0.0.1` is local-only and does not auto-advertise. Use `0.0.0.0:PORT` (or a LAN IP) for other devices. |
| Browsers | Page JavaScript cannot browse mDNS. Open a typed URL, a `.local` hostname you already know, or launch with `tesmartctl --via auto kit`. |
| Hubitat | The Hubitat package expects a configured base URL. It does not browse mDNS; enter the listener’s LAN IP (or a stable hostname) in Manager. |
| Multiple listeners | Two switches / two hosts both advertising need distinct `--mdns-name` values; clients must pass `--mdns-name` (or save one). |
| Not the switch | Finding the listener does not change the switch’s own IP. Configure that with `tesmartctl --host …` / `config set host` on the **listener host**. |
| Stale cache | A saved listener URL can point at an old IP or port after the listener moves. After a client install that URL is `TESMART_CLIENT_VIA`. With no client connection it is `TESMART_VIA`. `tesmartctl --via auto kit` keeps browsing while that listener stops answering and attaches to the new advertisement, then updates the saved URL. Other `--via auto` commands already browse on each run. A typed `--via http://…` stays on that address until you change it. |

## Fallback when discovery fails

`tesmartctl --via auto kit` does **not** exit when nothing is advertising. The window opens and waits, then attaches when the listener appears (last saved `TESMART_VIA` if there is one, otherwise the next mDNS browse). Discover stays on after that first connection, including when the listener was already up at launch. The same host and port coming back is picked up by the kit's own poll when that process still advertises the mDNS name this client is using (`--mdns-name`, or the saved client name: `TESMART_CLIENT_MDNS_NAME` when a client connection is saved, otherwise `TESMART_MDNS_NAME`). The listener publishes that name as `mdns_name` on `GET /version`, `GET /status`, `GET /api/state`, and the SSE `hello` frame. If a different instance name answers on that same address, the reconnect fails: the kit and panel stay offline and do not send commands to it. When the attached listener stops, the kit browses again every few seconds and loads the same mDNS name from a new host or port without restarting the window. It stays offline until that name is advertising. The saved listener URL (`TESMART_CLIENT_VIA` after a client install, otherwise `TESMART_VIA`) is updated only when it attaches to that name. Other `--via auto` commands (`status`, `input`, …) still error immediately when the browse is empty. A typed `--via http://…` URL is not re-browsed; if that launch also has an mDNS name, a different name on the saved address still fails the reconnect and the kit stays on that address, offline.

Use these in order when `discover` finds nothing or `--via auto` errors:

### 1. Typed HTTP base URL (always works if the port is open)

```bash
tesmartctl --via http://192.168.1.20:8080 status
tesmartctl --via http://192.168.1.20:8080 input 3
tesmartctl --via http://192.168.1.20:8080 banner "Hello"
tesmartctl kit 'http://192.168.1.20:8080/kit?app=1' --fresh
curl http://192.168.1.20:8080/version
```

On the same machine as the listener:

```bash
tesmartctl --via http://127.0.0.1:8080 status
# or omit --via and use banner/kit defaults:
tesmartctl banner --listen 8080 "Hello"
tesmartctl kit --listen 8080
```

### 2. Save a stable default

```bash
tesmartctl discover --mdns-name OfficeHDMI --save
# or set by hand in ~/.config/tesmartctl/env:
# TESMART_VIA=http://192.168.1.20:8080
# TESMART_MDNS_NAME=OfficeHDMI
```

After `--save`, later `--via auto` still browses, but prefers the remembered name/URL when several services exist.

### 3. Hostname instead of IP

If your LAN resolves `.local` or you have DHCP DNS:

```bash
tesmartctl --via http://Waynes-Mac-Mini.local.:8080 status
```

### 4. Talk to the switch directly (no listener)

When you only need a one-shot and the listener is down:

```bash
tesmartctl --host 192.168.1.10 status
tesmartctl --host 192.168.1.10 input 3
tesmartctl config set host 192.168.1.10
```

That path never uses mDNS. Prefer the listener for kit, panel, Hubitat, banners, and shared access so only one TCP session owns the switch.

### 5. Confirm the listener is reachable

```bash
# On the listener host:
tesmartctl listen --http 0.0.0.0:8080 --panel --mdns-name OfficeHDMI

# From any client:
curl -sS --connect-timeout 2 http://192.168.1.20:8080/version
ping -c 1 192.168.1.20
```

If `curl` works but `discover` does not, the problem is **multicast / mDNS**, not the HTTP API — stay on `--via http://…` or Hubitat’s typed base URL.

## Related

- [`listener.md`](listener.md) — HTTP routes, callbacks, SSE  
- [`hubitat.md`](hubitat.md) — typed listener host/port in Manager  
- [`panel.md`](panel.md) — kit / panel over the listener  
