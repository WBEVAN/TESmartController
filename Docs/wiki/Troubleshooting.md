# Troubleshooting

## Listener dies or stops answering after I close the terminal

`tesmartctl quickstart &` only backgrounds the job in that shell. Closing the terminal can hang up the session or leave stderr pointed at a dead TTY, so HTTP looks dead (`curl` empty reply / mesh “Remote end closed”) while the process may still show in `ps`.

Detach logs from the terminal:

```bash
nohup tesmartctl quickstart --mesh >>/tmp/tesmartctl.log 2>&1 </dev/null &
disown
```

Omit `--mesh` when you are not using mesh. Prefer the boot service (no clone needed after pip install):

```bash
sudo tesmartctl service install --mesh
```

Detail: [Docs/service-ubuntu.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/service-ubuntu.md) / [Docs/service-macos.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/service-macos.md).

## Kit / panel won’t load

- Confirm the server is running: `tesmartctl install` once, then `tesmartctl quickstart`
- Open `http://127.0.0.1:8765/kit` (or your `--host` / `--port`)
- If another process holds port 8765, stop it or pick a free `--port`
- After a UI upgrade, hard-refresh or open `/kit?fresh=1` / `/panel?fresh=1` so static JS reloads

## Kit shows offline after the switch was powered off

- **CONTROLLER OFFLINE** means `/api/state` could not reach the HDMI switch (502), or the listener dropped without a shutdown notice
- SSE to the listener can stay up while the switch is down; the kit polls about every **2s** until the switch answers again
- The listener opens a fresh TCP session to the switch on the next command after a dropped LAN link; you do not need to restart `quickstart` / `listen` when the switch comes back
- If there is no command traffic, the listener still probes on a backoff and reconnects on its own when the switch answers again (kit/Hubitat get an `online` notice)
- If commands succeed again first, the listener clears the down state immediately from that traffic (no need to wait for the probe)
- **CONTROLLER SHUTDOWN** means the listener stopped with Ctrl-C and sent `shutdown` before it closed. Input buttons stay as they were until the listener starts again
- If reconnect still feels stuck, hard-refresh the kit so you have current JS

## Kit looks wrong / prefs stuck (macOS app)

```bash
tesmartctl kit --fresh
```

That skips saved window / appearance prefs for one launch.

## `status` / `input` times out

- Ping / confirm switch LAN IP (default `192.168.1.10:5000`)
- Only one TCP client should own the session long-term — prefer the listener
- Try RS232 with `--serial` if LAN is unreliable
- Increase `--timeout` if the switch is slow to reply

## Banner does nothing / appears late

- Banners need `listen --http` (and `--panel` if you want the UI)
- Sticky banners stay until `tesmartctl banner --dismiss`
- Banners are **local UI only** — they do not change the switch’s hardware display
- With a current kit/panel, banners arrive over SSE immediately; if you still wait several seconds, hard-refresh (`?fresh=1`) so the EventSource client is loaded

## Hubitat shows offline / wrong input

- Base URL must reach the listener from the Hub (use LAN IP, not `127.0.0.1`, on the Hub)
- Firewall: allow Hub → listener port
- Re-run Manager setup / refresh children
- **Status** on the Manager main screen reads `GET /status` and shows the server version and active input
- `healthStatus` **shutdown** means the listener stopped with Ctrl-C. Starting the listener posts `online` and Hubitat returns to **online**
- `healthStatus` **offline** means a crash or a lost connection, with no shutdown notice
- Enable callbacks if you change inputs from kit/CLI and need Hubitat to follow

## `discover` / `--via auto` finds nothing

- Install the extra: `pip install 'tesmartctl[mdns]'`
- Listener must bind a LAN address (`0.0.0.0:PORT` or a real IP), not only `127.0.0.1`
- Guest Wi‑Fi / AP isolation / some mesh VLANs block multicast — use a typed URL instead:

```bash
tesmartctl --via http://192.168.1.20:8080 status
curl http://192.168.1.20:8080/version
```

- Several listeners: pass `--mdns-name` (or `discover --save` once)
- Full checklist: [mDNS](mDNS) / [Docs/mdns.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/mdns.md)

## Images / README kit screenshot outdated on GitHub

Local `Docs/images/*.png` updates need a commit and push before GitHub (and this wiki’s raw image URLs) show the new look.

## More

- [Setup](Setup)
- [mDNS](mDNS)
- [Docs/listener.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/listener.md)
- [Docs/mdns.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/mdns.md)
- [Docs/hubitat.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/hubitat.md)
