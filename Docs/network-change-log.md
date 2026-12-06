# Network change confirmation log

Changing the switch's IP address, port, gateway, or mask is the one operation that can take it out of reach, and recovery needs an RS232 cable. Whoever accepts the [risk notice](protocol.md) is the person who has to recover the switch, so every accepted change leaves a record of what the switch held, what it was told to hold, who accepted, and what it reported afterwards.

This applies to every way of writing these settings: `tesmartctl net set --yes` and the panel's **Change address** dialog (`POST /api/network`).

## Where it is

`network-changes.jsonl`, in the same directory as the env file (by default `~/.config/tesmartctl/network-changes.jsonl`; it follows `--env-file` and `TESMART_ENV_FILE`). The file is private to its owner (mode `0600`) and is only ever appended to. It is JSON Lines: one JSON object per line.

`net set` prints the location and change id when it finishes, and its `--json` output carries them as `confirmation_log`. The panel's final step shows them, and `POST /api/network` returns them as `confirmation_log`.

## Two entries per change

Both entries share a `change_id`.

**`accepted`** is written the moment the acceptance is given, **before anything is sent to the switch**.

| Field | Meaning |
| --- | --- |
| `current` | What the switch held just before the change (`ip`, `port`, `gateway`, `mask`; `null` when it did not report one). |
| `requested` | Only the settings being changed, exactly as entered. |
| `new` | The full resulting settings: `current` with `requested` applied. Unchanged settings are carried over. |
| `source` | `cli` or `panel`. |
| `acknowledged` | What the user did to accept: `["--yes"]` on the command line, `["confirm", "accept_risk"]` in the panel or API. |
| `user`, `machine` | The operating-system user and host of the process that wrote the entry. |
| `client` | The network address of the caller, for the panel and API. `null` for the CLI. |
| `switch` | The switch endpoint. `simulated` is `true` for `--simulate`. |
| `notice` | The risk notice text in force when the user accepted it, so later rewording does not change the record. |
| `time`, `tesmartctl` | UTC timestamp and tesmartctl version. |

**`result`** is written after the read-back.

| Field | Meaning |
| --- | --- |
| `outcome` | `confirmed` (every value read back as requested), `mismatch` (the switch reports something else), or `failed` (the write raised an error). |
| `stored` | What the switch reports after the write. For `failed`, what it holds now, when it could be read: a partial write matters for recovery. |
| `acknowledged`, `verified` | Per setting: the switch answered `OK`, and the read-back equals the request. |
| `error` | The error text for `failed`, otherwise `null`. |

Example (a change of IP only):

```json
{"event": "accepted", "change_id": "5c91…", "source": "cli", "acknowledged": ["--yes"],
 "current": {"ip": "192.168.1.10", "port": "5000", "gateway": "192.168.1.1", "mask": "255.255.255.0"},
 "requested": {"ip": "192.168.1.50"},
 "new": {"ip": "192.168.1.50", "port": "5000", "gateway": "192.168.1.1", "mask": "255.255.255.0"}, "…": "…"}
{"event": "result", "change_id": "5c91…", "outcome": "confirmed",
 "stored": {"ip": "192.168.1.50", "port": "5000", "gateway": "192.168.1.1", "mask": "255.255.255.0"},
 "verified": {"ip": true}, "error": null, "…": "…"}
```

## A change that cannot be recorded is refused

The log is the point of the exercise, so it fails closed:

* If the current settings cannot be read from the switch, nothing is written.
* If the `accepted` entry cannot be written (disk full, no permission, the path is a directory), nothing is written to the switch. `net set` exits `1` and says `Nothing was written to the switch`; the panel returns an error with the same words.
* If only the `result` entry cannot be written, the change has already happened. It is reported as a warning (`log_warnings` in the API) and the `accepted` entry stays in the file.

## With a mesh

Only the listener that owns the switch's TCP session writes to the switch. A command run on a mesh client is sent through that proxy, so the client logs the acceptance on its own host (`source: cli`) and the proxy logs the write on its host (`source: panel`, with the client's address). Each host's file records what that host saw.

## Reading it

```bash
tail -n 2 ~/.config/tesmartctl/network-changes.jsonl | python -m json.tool --json-lines
```

The file is never trimmed or rotated by tesmartctl; keep or remove it as you see fit.

## Where it lives in the code

`tesmart/netlog.py`: `NetworkChangeLog` stores entries, and `ConfirmedNetworkWriter` runs the read, log, write, log sequence. `cmd_net` in `tesmart/cli.py` and `_action_network_set` in `tesmart/panel.py` both go through the writer, so the two paths cannot drift apart.
