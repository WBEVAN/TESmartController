# Mesh support (experimental)

**Status: experimental** — TCP switches only; **off by default** (explicit `--mesh` required on `listen` / `quickstart`). Expect sharp edges. Hubitat Manager **1.8.0+** can Discover the `…-mesh` group name and follow `listener.base_url` on callbacks when mesh failover is enabled in the app.

## What it is for

Mesh lets **more than one** `tesmartctl` listener aim at the **same** HDMI switch over LAN, without opening two TCP sessions to the box.

Typical reasons to turn it on:

1. **Host move without a blackout** — start a second listener on the new machine, let it join, stop the old one; a survivor becomes the switch owner.
2. **Failover** — another mesh peer can take over the TCP session when the proxy goes away on purpose (**Ctrl-C** / stop) **or** abruptly (listener crash, `kill -9`, host reboot, power or network loss). Graceful leave pushes peers to elect immediately; hard loss is caught by the mesh health watcher within a few seconds.
3. **Spare front door** — every peer still serves `/kit` and `/panel` under its own name; switch commands from a mesh client are relayed to whoever currently owns the session.

Without mesh, two listeners on one switch fight over the TESmart TCP port. Mesh elects a single **proxy** (switch owner). Other mesh peers are **clients**: they share config from the proxy and relay switch work through it.

Clients that should **follow failover** (floating kit, `--via auto`) should resolve the shared **group name** (for example `OfficeHDMI-mesh`), not a single host’s **instance name**. Sticky clients keep using the instance name. The two are different things; see [Names](#names-instance-name-vs-group-name).

Hubitat push callbacks fire from the **proxy only**, but **any** mesh peer can become proxy after failover. So every host in the mesh must be able to **reach Hubitat** (the callback URL on the hub). Likewise, Hubitat must be able to reach whichever host is currently proxy if you use a typed Manager base URL — update that URL after a host move until discovery for Hubitat exists.

## Names: instance name vs group name

A mesh involves three identifiers. Two are names, and they are easy to confuse.

| Term | What it identifies | Example | Set with | Env key | API / mDNS field |
|---|---|---|---|---|---|
| **Switch identity** | The HDMI switch the mesh is built around. Not a name. It decides **who is in the group**. | `tcp:172.16.0.222:5000` | `TESMART_HOST` + `TESMART_PORT` | same | `switch_id` (APIs), `switch` (TXT) |
| **Instance name** | **One listener** (one process on one host). Unique per node, and advertised by that node for as long as it runs. | `OfficeHDMI`, `OfficeHDMI2` | `--mesh-instance-name` | `TESMART_MDNS_NAME` | `mdns_name` |
| **Group name** | **The whole mesh.** Shared by every node, and advertised only by the current proxy, so it always points at whoever owns the switch. | `OfficeHDMI-mesh` | `--mesh-group-name` (optional) | `TESMART_HTTP_MESH_MDNS_NAME` | `mesh_mdns_name` (APIs), `mesh_name` (TXT; `kind=mesh` marks the group name's own advertisement) |

Rules:

* **Membership comes from the switch identity only.** Instance names and the group name play no part in deciding who is in the group.
* **The group name is not derived from the switch address.** By default it is the instance name of the **first node that becomes proxy**, plus `-mesh` (`OfficeHDMI` → `OfficeHDMI-mesh`). Pass `--mesh-group-name` to choose it yourself, or to name the group you want to join.
* **The group name belongs to the group, not to a node.** Each node saves it, and a joining node adopts the group's name, replacing any value it had. After failover the new proxy advertises the **same** group name, not its own `{instance}-mesh`.
* **The group name must not match any instance name.**
* **Pin by intent:**

| Client intent | Pin | Example |
|---|---|---|
| Stay on one host | Instance name | `--mdns-name OfficeHDMI` |
| Follow whoever is proxy | Group name | `--mesh-group-name OfficeHDMI-mesh` |

Older text, some CLI output (`Failover mDNS:` in `mesh status`), and Hubitat Manager's "mesh failover" option call the group name the **failover name** or **mesh alias**. They all mean the group name.

### The two parameters

You give a listener an **instance name** and, optionally, a **group name**:

| Parameter | What it means | If you leave it out |
|---|---|---|
| `--mesh-instance-name NAME` | This listener's own name. Unique per host. | The usual default: this computer's hostname (for `quickstart`, the name saved by `install`). |
| `--mesh-group-name NAME` | The mesh group to join. If no group with that name exists yet, this listener creates it. | **Auto-generated**, as before: the first proxy's instance name plus `-mesh` (`OfficeHDMI` → `OfficeHDMI-mesh`). |

They work on `listen --http … --mesh`, `quickstart --mesh`, and `service install` / `service show`. On `listen` and `quickstart` they need `--mesh`; without it they are ignored with a warning. `service install` and `service show` treat either name as `--mesh`.

* **A listener is checked against its switch.** If you name a group that the LAN already advertises for a **different** switch, startup stops with an error and nothing is saved. Naming a group that is not on the LAN yet is fine; this listener creates it. A listener that joins a group without naming it is checked by the proxy, which refuses a join from a different switch.
* **Client applications are not checked.** The kit, `--via auto`, and `discover` do not own a switch, so they can follow any group (or any instance). They take one name, given as `--mdns-name` or `--mesh-group-name`; the two flags are the same, so use whichever reads better for what you are pinning. Giving both with different names is an error.
* **The announcement is unchanged.** The group name is still advertised only by the proxy, with the same mDNS and API fields as before.

**Old parameters still work, with a warning:**

| Old | Use instead | Warns |
|---|---|---|
| `--mesh-mdns-name NAME` | `--mesh-group-name NAME` | Always. |
| `--mdns-name NAME` on a mesh listener | `--mesh-instance-name NAME` | Only with `--mesh`. A standalone listener keeps using `--mdns-name` with no warning. |

The warning names the new flag and repeats your value. If a new flag and its old equivalent are both given with different values, startup stops with an error.

## How it connects

Steady state: one TCP session to the switch, clients relay through the proxy, the kit follows the group name, Hubitat callbacks leave from the proxy (every mesh host must still be able to reach Hubitat).

```mermaid
flowchart LR
  subgraph LAN["LAN"]
    SW["TESmart HDMI / KVM<br/>TCP :5000"]
    P["Proxy listener<br/>instance OfficeHDMI<br/>+ group name OfficeHDMI-mesh"]
    C["Mesh client<br/>instance OfficeHDMI2"]
    KIT["Floating kit<br/>--mesh-group-name OfficeHDMI-mesh"]
    PANEL["/panel on either host"]
    HE["Hubitat<br/>callback URL"]
  end

  P -->|"owns HDMI TCP"| SW
  C -.->|"relay switch / shared API"| P
  C -.->|"config pull / join"| P
  KIT -->|"HTTP /kit · SSE"| P
  PANEL --> P
  PANEL --> C
  P -->|"POST callbacks"| HE
  C -.->|"must reach Hubitat<br/>after promote"| HE
  HE -.->|"typed Manager URL<br/>→ current proxy"| P
```

After the proxy is gone (Ctrl-C **or** crash / host down), a survivor opens TCP, advertises the same group name, and Hubitat POSTs move with it:

```mermaid
flowchart LR
  subgraph After["After failover"]
    SW2["TESmart HDMI / KVM"]
    NEW["New proxy<br/>was client OfficeHDMI2<br/>now advertises group name OfficeHDMI-mesh"]
    KIT2["Kit · --via auto<br/>rebrowse group name"]
    HE2["Hubitat"]
  end

  NEW -->|"owns HDMI TCP"| SW2
  KIT2 -->|"HTTP /kit"| NEW
  NEW -->|"POST callbacks"| HE2
  HE2 -.->|"update typed base URL<br/>if host/port changed"| NEW
```

## Quick start

```bash
# On each host that should participate (same TESMART_HOST / TESMART_PORT):
tesmartctl listen --http 0.0.0.0:7272 --panel --mesh --mesh-instance-name OfficeHDMI
# second host (its own instance name; the group name is learned at join):
tesmartctl listen --http 0.0.0.0:7273 --panel --mesh --mesh-instance-name OfficeHDMI2

tesmartctl mesh status
# Kit that follows whoever is proxy (pins the group name):
tesmartctl --via auto kit --mesh-group-name OfficeHDMI-mesh
```

Also: `tesmartctl quickstart --mesh`. **Mesh is opt-in only:** both `listen --http` and `quickstart` join a mesh **only** with an explicit `--mesh`. A leftover `TESMART_HTTP_MESH=1` in the env file does not start mesh. Use `--no-mesh` to clear the persisted flag / force standalone.

Each node needs its own **instance name**. Peers are grouped by **switch identity** (`tcp:host:port`), not by name, and all of them share one **group name**.

## Build a mesh step by step

Terms are defined in [Names](#names-instance-name-vs-group-name). In short: every node has its own **instance name**, the whole mesh shares one **group name**, and membership comes from the **switch identity**.

The group name is set once, by the first node that becomes proxy (or by `--mesh-group-name`, if you pass it). Every later node adopts it when it joins. See [The two parameters](#the-two-parameters).

### 1. Start the first node (sets the group name `OfficeHDMI-mesh`)

```bash
tesmartctl listen --http 0.0.0.0:7272 --panel --mesh --mesh-instance-name OfficeHDMI
```

Nothing else for this switch is on the LAN, so this node wins the election, opens the switch TCP session, and becomes proxy. It then saves `TESMART_HTTP_MESH_MDNS_NAME=OfficeHDMI-mesh` and advertises two mDNS services:

* `OfficeHDMI` — its **instance name**
* `OfficeHDMI-mesh` — the mesh's **group name** (`kind=mesh`, `role=proxy`)

The group name was auto-generated here. To choose it instead, add `--mesh-group-name NAME`:

```bash
tesmartctl listen --http 0.0.0.0:7272 --panel --mesh --mesh-instance-name OfficeHDMI --mesh-group-name OfficeHDMI-mesh
```

See the cold-start note under [Prerequisites and pitfalls](#prerequisites-and-pitfalls) for why naming the group explicitly on every node is worth considering.

### 2. Start every other node (joins the group)

```bash
tesmartctl listen --http 0.0.0.0:7273 --panel --mesh --mesh-instance-name OfficeHDMI2
```

Requirements for a joining node:

* Same `TESMART_HOST` and `TESMART_PORT` as the first node (same switch identity).
* A **different instance name** (`--mesh-instance-name`).
* `--mesh` set explicitly.
* No group name needed. A joining node learns it from the proxy. To say which group to join, add `--mesh-group-name OfficeHDMI-mesh`. The listener then checks that the group is for its own switch and refuses to start otherwise. A different value than the group's own is replaced at join.

What happens at startup:

1. The node browses mDNS for a `kind=mesh` service (or any `role=proxy` peer) whose `switch` matches its own. It does not need the name in advance; it takes the host and port from the advertisement.
2. It checks that `GET /mesh` on that host answers as a proxy for the same switch.
3. It does **not** open switch TCP. It sends `POST /mesh/join`.
4. The reply carries the **group name**. The node saves it as its own `TESMART_HTTP_MESH_MDNS_NAME`. If the node was started with a different `--mesh-group-name`, the group's name replaces it.
5. It pulls shared config from the proxy (names, banners, callbacks, cycle, peek-follow). Its own instance name, HTTP bind, and kit prefs stay local.

The joining node advertises only its **instance name** (`OfficeHDMI2`, `role=client`). It does not advertise the group name `OfficeHDMI-mesh` unless it later becomes proxy.

### 3. Check it

```bash
tesmartctl mesh status
curl http://127.0.0.1:7273/mesh
```

`mesh status` lists the group name (printed as `Failover mDNS:`), the proxy, and every client. The `/panel` Mesh card shows the same.

### 4. Point clients at the group name

```bash
tesmartctl --via auto kit --mesh-group-name OfficeHDMI-mesh
```

If `OfficeHDMI` stops, `OfficeHDMI2` becomes proxy and advertises the **same** group name `OfficeHDMI-mesh` that it learned in step 2, not `OfficeHDMI2-mesh`. Clients pinned to the group name keep working without a change.

### Prerequisites and pitfalls

* **The node that owns the switch must also run with `--mesh`.** A standalone listener does not advertise `mesh=1`, so a joiner cannot find it and will try to open its own TCP session. Restart the owner with `--mesh` first.
* **Joining depends on mDNS browse.** If the joining host cannot see the proxy's advertisements (multicast blocked, `zeroconf` missing, different network segment — see [`mdns.md`](mdns.md) limitations), it sees no existing group and elects itself as the first node. Confirm `tesmartctl discover` lists the proxy from that host before enabling mesh.
* **Cold start: the group name depends on who starts first, unless you set it.** With no `--mesh-group-name` and no saved group name, each node derives its own default (`OfficeHDMI-mesh`, `OfficeHDMI2-mesh`). If two such nodes start at the same moment, neither sees the other, so both elect themselves, and both may hold a switch session for a few seconds. On the next watcher check (about 3 seconds) the younger node yields, joins the older one, and adopts the older node's group name. Which node is older is decided by start time, so the mesh can end up with either node's default name. To avoid this, either start the first node and let it come up before the next, or pass the **same** `--mesh-group-name OfficeHDMI-mesh` on every node. Every node then claims the same group name, only one can register it, and a node that cannot register it joins the one that did (see Dual-proxy guard).
* **The group name is shared state.** Each node saves it in its env file, so a restarted node keeps using it. To rename the group, stop every node and start the first one with the new `--mesh-group-name`; the others adopt it as they join.

---

## Reference

### Instance name and group name

Defined in [Names](#names-instance-name-vs-group-name). Each peer keeps its own **instance name** (DNS-SD, `OfficeHDMI`, `OfficeHDMI2`, …). The elected **proxy** also advertises a second, shared name, the **group name**, so clients that should follow failover can pin it without changing resolve logic.

| Client intent | Use |
|---|---|
| Sticky to one host | Instance name (`--mdns-name OfficeHDMI`) |
| Follow whoever is proxy | Group name (`--mesh-group-name OfficeHDMI-mesh`) |

Default group name: `{instance}-mesh` of the first node to become proxy (persisted as `TESMART_HTTP_MESH_MDNS_NAME`). If that instance name already ends in `-mesh`, `-alias` is used instead. Override with `--mesh-group-name` / the env key. Joining peers learn the group name from `/mesh/join` and, on promotion, advertise **that same** group name (not their own `{name}-mesh`). Mesh clients do not advertise it. `tesmartctl discover` groups instance peers under the group name when present.

Listeners publish both `mdns_name` (instance name) and `mesh_mdns_name` (group name) on `/version`, `/status`, `/api/state`, and SSE `hello`. Kit/panel identity checks accept **either** name.

**Kit failover:** launch with `--via auto --mesh-group-name <group-name>` (`--mdns-name <group-name>` is the same flag under its older name; the saved client name also works). When the proxy stops, the kit’s native watcher browses and reloads `/kit` on the new endpoint.

**`/api/state` stays in-memory** on the hot path (cached active input; no HDMI I/O), so kit/panel do not hang while promote opens TCP.

**Rejoin:** election prefers an existing `role=proxy` peer so a restarted listener joins instead of stealing.

**Dual-proxy guard:** only the proxy may advertise the group name. If a node claims proxy but **fails to register** that name (`NonUniqueName` — already on the LAN), it **joins or stands down** to that owner and closes local HDMI TCP — even when HTTP to the owner briefly fails — so two listeners never both hold the switch. Election still ignores a stale group-name record that points at an unreachable host when the name is free to claim.

## Locked decisions

| Topic | Decision |
|---|---|
| Default | Mesh off unless explicitly enabled |
| Maturity | **Experimental** in 0.0.7.19 |
| Kit UI | No dedicated mesh chrome; status on `/panel` |
| Serial / RS232 | Out of scope (TCP only for now) |
| Hubitat / sticky URLs | Every mesh host must reach the Hubitat callback URL. Manager **1.8.0+**: mDNS Discover → pick `…-mesh` → optional **Follow listener endpoint** (mesh path only; Hubitat 2.5.1+) |
| Clock skew | Election prefers refreshed `uptime` (effective start ≈ now − uptime) when present, else `started_at`. Tie-break: mDNS instance name, then base URL. See [Boards without a real-time clock](#boards-without-a-real-time-clock) |

## Roles

| Role | Switch TCP | HTTP | Behavior |
|---|---|---|---|
| **Proxy** | Owns the only session | Normal panel / API / kit HTTP | Accepts joins; executes switch ops; owns canonical env (names, banners, enablement, cycle, callbacks, `last_sent`); outbound Hubitat POSTs |
| **Mesh client** | No switch session | Own mDNS + HTTP | Relays switch/shared routes to the proxy; mirrors env; local SSE for kit/panel |
| **Non-mesh** (default) | Own session | Unchanged | Mesh peers warn if a standalone listener targets the same switch |

## Startup (`--mesh` / quickstart with mesh on)

1. Resolve switch id from `TESMART_HOST` + `TESMART_PORT` (serial paths refuse mesh).
2. Browse mDNS (`_wbevan-tesmart._tcp`).
3. **If the group name (or any live `role=proxy` peer) already exists for this switch:** join that host — **do not** open TCP or try to claim the group name.
4. Else keep peers with `mesh=1` and the same `switch` id and elect (oldest `started_at`).
5. If join fails: re-browse; only become proxy when no live group-name owner remains.
6. If none (or last standing): open the switch, become proxy, advertise mesh TXT + group name.
7. Background: watch proxy health; on loss, re-elect (may open TCP and become proxy).

## Relay vs local

**Relay to proxy:** input / next / previous / peek / cycle start·stop; buzzer / LED / autodetect / network write; names; enable/disable; peek-default / peek-follow; banner; callbacks (canonical list on proxy); switch fields of status / `/api/state`.

**Local on every node:** static `/panel`, `/kit`, `/static`; **own instance mDNS name** (`TESMART_MDNS_NAME`); HTTP bind; `/mesh` self view; kit prefs file (`kit.json`) — look/feel is not overwritten from the proxy. Config pull from the proxy shares switch/panel state (names, banners, callbacks, cycle, **peek-follow**, etc.) and the **group name** (`TESMART_HTTP_MESH_MDNS_NAME`) — it must not rewrite another host’s instance name. On promote, the new proxy reloads banner history and peek-follow from that synced env. Outbound Hubitat callbacks (including peek-follow) fire from the **proxy only**; after promote, that is whichever peer won, so Hubitat must stay reachable from all mesh instances.

## APIs

### mDNS TXT additions

| Property | Meaning |
|---|---|
| `mesh` | `1` when mesh enabled |
| `switch` | `tcp:host:port` |
| `started` | Unix epoch (ms) at process start, re-derived as now − uptime on every TXT refresh (corrects itself after NTP steps the clock) |
| `uptime` | Seconds since process start on the monotonic clock (refreshed on TXT updates; used for election in preference to `started`) |
| `role` | `proxy` \| `client` |
| `mesh_name` | **Group name** (shared DNS-SD name; the same on every node) |
| `kind` | `mesh` on the group name's own advertisement only (never on an instance) |
| `link` | `up` when this process owns HDMI TCP; `down` for clients or a proxy still opening |

### HTTP

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/mesh` | Self: role, switch_id, started_at, uptime, proxy, peers[], generation, link |
| `GET` | `/mesh/peers` | Peer list |
| `POST` | `/mesh/join` | Client → proxy announce |
| `POST` | `/mesh/leave` | Graceful leave / resign |
| `POST` | `/mesh/proxy-leaving` | Resigning proxy → clients elect now |
| `GET` | `/mesh/config` | Portable dump wrapper |

Feature tag `"mesh"` on `/compat`. `/version`, `/status`, and `/api/state` include a `mesh` object.

## Panel

- **Mesh** card: role, switch id, proxy URL, peer table, conflict warnings.
- **Connect info** modal: mesh role, proxy, peer count.
- API explorer lists `/mesh*`.

## Failover and moves

**Graceful leave** (Ctrl-C / clean process exit): the proxy pushes `POST /mesh/proxy-leaving` to known clients so they elect immediately.

**Abrupt failure** (crashed or killed `tesmartctl`, whole machine down, or the proxy host unreachable): peers cannot get a resign push. The mesh watcher (~every 3s `GET /mesh` / discovery) notices the proxy is gone and runs the same election. Failover is slower than a clean resign by roughly that interval, but it does not require a polite shutdown.

Promote rebinds the callback watcher, peeker, and cycler onto the new TCP session and retries open if the old proxy still holds the port briefly.

**Planned move:** start B with mesh → joins A → stop A → B (or another survivor) becomes proxy. Update Hubitat / typed URLs if the host or port changed.

## Boards without a real-time clock

Single-board computers such as the Luckfox have no battery-backed clock. They boot with a stale wall-clock time (often the date the OS image was built), and NTP corrects it only after services, including `tesmartctl`, have started. A start time read once from the wall clock would stay years in the past for the life of the process. `discover` would then show uptimes like `up 28181h`, and in an election the just-rebooted board would look like the oldest node and could take the proxy role from a peer that has really been up for weeks.

So mesh timing never depends on when the wall clock was read:

* **Uptime** is measured on the monotonic clock, which NTP never steps.
* **`started`** is recomputed as now − uptime each time the mDNS TXT record refreshes (about every 3 s). Before NTP syncs it can show the stale date, but uptime is already right, and the start time corrects itself within one refresh of the clock being set.
* **`/mesh/join`** carries `uptime` as well as `started_at`. The proxy ages that uptime on its own monotonic clock, so its peer list stays right even though a client joins only once. Clients that predate the field send only `started_at`, which the proxy keeps as before.
* **Elections** rank this node by its monotonic uptime (`elect_proxy(self_uptime=…)`, the watcher's yield check), never by a start time captured at boot.

Waiting for time sync in the service unit is not a substitute: images that run classic `ntpd` never reach `time-sync.target`, and a board that cannot reach an NTP server would never start.

Code: `ProcessClock` in `tesmart/process_clock.py`; `MeshController.started_at` / `uptime_sec()` in `tesmart/mesh.py`.

## CLI

```bash
tesmartctl listen --http … --mesh [--mesh-instance-name NAME] [--mesh-group-name NAME]
tesmartctl quickstart --mesh [--mesh-instance-name NAME] [--mesh-group-name NAME]
sudo tesmartctl service install --mesh [--mesh-instance-name NAME] [--mesh-group-name NAME]
tesmartctl mesh status
tesmartctl --via auto mesh status
```
