# tesmartctl wiki

Control TESmart 8- and 16-port HDMI / KVM switches over LAN or RS232 — CLI, HTTP listener, floating kit, full panel, Hubitat, and Stream Deck.

**Independent community project.** Not affiliated with or endorsed by TESmart.

## Start here

1. [Setup](Setup) — install the package and reach the switch
2. [Windows](Windows) — Python and pip, double quotes, and `start` for the server and a client
3. [Quick start](Quickstart) — `tesmartctl install`, then `tesmartctl quickstart` on the server
4. [Client install](Client-Install) — `tesmartctl install` on another computer, then `tesmartctl --via auto kit`
5. [Floating kit](Floating-Kit) — floating UI application kit (`/kit`, `tesmartctl kit`)
6. [Hubitat](Hubitat) — Manager app, controller, child inputs, push callbacks
7. [Control panel](Control-Panel) — browser-only control panel at `/panel`
8. [Listener & HTTP](Listener-and-HTTP) — URLs, SSE vs Hubitat callbacks, Stream Deck / Companion
9. [mDNS](mDNS) — advertise / discover / `--via auto`, limits, typed-URL fallback
10. [Mesh (experimental)](Mesh) — multi-listener failover for one TCP switch
11. [CLI reference](CLI-Reference) — everyday commands (input, peek, cycle, banner, names, enable, disable)
12. [Troubleshooting](Troubleshooting) — offline kit, reconnect, close-terminal / `nohup`, banners, `--fresh`

## Also in the repo

| Doc | Role |
| --- | --- |
| [Project site](https://wbevan.github.io/TESmartController/) | GitHub Pages landing |
| [README](https://github.com/WBEVAN/TESmartController#readme) | Install + command overview |
| [Docs/install.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/install.md) | `tesmartctl install` questionnaire |
| [Docs/service-ubuntu.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/service-ubuntu.md) | `sudo tesmartctl service install` (Ubuntu systemd) |
| [Docs/service-macos.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/service-macos.md) | `sudo tesmartctl service install` (macOS launchd) |
| [Docs/panel.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/panel.md) | Kit + panel detail |
| [Docs/listener.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/listener.md) | Line protocol + HTTP routes |
| [Docs/mdns.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/mdns.md) | mDNS discovery + connection fallbacks |
| [Docs/mesh.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/mesh.md) | Mesh support (experimental) |
| [Docs/hubitat.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/hubitat.md) | Hubitat package detail |
| [Docs/streamdeck.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/streamdeck.md) | Elgato Stream Deck plugin (Marketplace) |
| [Docs/protocol.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/protocol.md) | Wire protocol |
| [Docs/embed.md](https://github.com/WBEVAN/TESmartController/blob/main/Docs/embed.md) | Embed input buttons on your page |
