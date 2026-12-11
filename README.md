# Notion–Obsidian Knowledge Bridge

[![Offline tests](https://github.com/wawhillock-cpu/notion-obsidian-bridge/actions/workflows/tests.yml/badge.svg)](https://github.com/wawhillock-cpu/notion-obsidian-bridge/actions/workflows/tests.yml)

A Python tool for exporting Notion pages and databases into local Markdown reference copies for Obsidian. Notion remains authoritative; this is a one-way mirror, not a complete backup or two-way sync.

**Status:** Tested source preview. 56 offline unit tests and a 14-check end-to-end demo pass from a fresh clone on Linux and macOS (December 11, 2026). Native setup and sustained live synchronization against a real Notion workspace are not yet validated in this public release.

## Try it in one minute (no Notion account needed)

```bash
git clone https://github.com/wawhillock-cpu/notion-obsidian-bridge.git
cd notion-obsidian-bridge
python3 demo.py
```

`demo.py` runs the real sync engine against a made-up workspace (a fictional community garden) and a throwaway vault. It makes no network calls and needs no token. It walks through five steps and checks each one:

1. **Dry run** – reads and renders everything, writes nothing; template and archived rows are skipped.
2. **First sync** – writes reference notes, a `Start Here.md` index and a `Sync Status.md` report; redacts a credential-looking line; turns child-page links into local links; leaves images as links back to Notion.
3. **Repeat sync** – nothing changes when Notion hasn't changed.
4. **Edit in Notion** – the reference copy updates and the previous version is kept as a backup.
5. **Edit locally, then in Notion** – your local edit is preserved, the new Notion version is saved separately, and the conflict is reported.

To open the result in Obsidian, keep the files: `python3 demo.py --keep ./demo-vault`, then open `demo-vault/Demo Vault` as a vault.

Sample output note:

```markdown
# Volunteer Handbook

> [!info] Reference copy
> Edit the [original in Notion](https://www.notion.so/...). This is a snapshot, not a live database.

> [!note]
> Welcome! Read this before your first shift.

### Opening checklist

1. Unlock the gate

| Day | Lead |
| --- | --- |
| Saturday | Sam (fictional) |

[Tool Shed Rules](Tool-Shed-Rules--<id>.md)
```

## Features

- Read-only Notion REST API access through an endpoint allowlist (GETs plus the read-only data-source query); refuses redirects; pagination and rate-limit handling.
- Markdown conversion, stable filenames, manifest tracking and repeatable exports.
- Preservation of local edits, conflict copies and backup protection; no partial exports.
- Best-effort redaction of token-like strings and credential lines.
- macOS Keychain and launchd; Windows DPAPI and Task Scheduler.
- Offline tests with synthetic API responses and temporary vaults.

## Architecture

```
Notion REST API (read-only)
  → validated page, row and block fetch (pagination, rate limits, change detection)
  → Renderer: Notion blocks and properties → Markdown with front matter
  → Publisher: path safety checks, manifest, backups, conflict copies
  → Obsidian vault: "Notion Reference" folder + Start Here + Sync Status
```

| File | Role |
| --- | --- |
| `bridge.py` | Engine: API client, renderer, collector, publisher |
| `mac_setup.py`, `mac_keychain.py` | macOS setup, Keychain token storage, launchd schedule |
| `win_setup.py`, `win_dpapi.py` | Windows setup, DPAPI token storage, Task Scheduler |
| `test_bridge.py` | 56 offline unit tests |
| `demo.py` | End-to-end offline demo with fictional data |
| `*.command`, `*.cmd` | Double-click launchers for macOS and Windows |

## Requirements

Python 3.9 or newer; Python standard library only (no `pip install`). On a Mac, the built-in `/usr/bin/python3` works. The engine, tests and demo run on Linux and macOS; the native installers are for macOS and Windows. The folder picker in setup uses Tkinter, which some Linux distributions package separately. No dedicated Linux installer is included.

Run the tests:

```bash
python3 -m unittest -v test_bridge.py      # Windows: py -3 -m unittest -v test_bridge.py
```

The tests use no real credentials and make no live Notion calls.

## Configure your own workspace

1. Create a Notion internal connection with Read content only; share only the intended pages and data sources.
2. Copy `defaults.json` to `defaults.local.json` (ignored by Git). The tracked defaults contain synthetic UUIDs, not working Notion IDs.
3. In the local copy, replace example data sources and pages with your own IDs and folder names, remove unused examples, set `notion_home` to your Notion page URL, and keep the output folder separate from personal notes. Setup rejects the synthetic IDs. The `api_version` is the version used by the original implementation; validate live API compatibility before trusting a deployment.
4. Run the platform installer, select an existing vault, and enter the token only at the hidden prompt. Use a fresh test vault for the first live run and review the first sync before enabling automatic refresh.

| Action | macOS | Windows |
| --- | --- | --- |
| First setup | `python3 mac_setup.py setup` | `py -3 win_setup.py setup` |
| Preview | `python3 mac_setup.py dry-run` | `py -3 win_setup.py dry-run` |
| Manual sync | `python3 mac_setup.py sync` | `py -3 win_setup.py sync` |
| Status | `python3 mac_setup.py status` | `py -3 win_setup.py status` |
| Enable hourly refresh | `python3 mac_setup.py enable` | `py -3 win_setup.py enable` |
| Pause hourly refresh | `python3 mac_setup.py pause` | `py -3 win_setup.py pause` |

The initial setup performs a live refresh after access checks.

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Copy defaults.json to defaults.local.json…` | Create your local config (step 2 above). |
| `Replace all synthetic example IDs before setup.` | Your local config still has the `00000000-…` example IDs. |
| `Selected folder has no .obsidian settings folder.` | Pick the vault folder itself, and open it in Obsidian once first. |
| `Another bridge run is already active.` | Wait for the scheduled run to finish, then try again. |
| `A Notion page changed during download.` | Someone edited during the sync; run it again. Previous copies are kept. |
| `Sync Status.md` lists conflicts | You edited a reference note locally. Your edit was kept; compare it with the version in the `Conflicts` folder, then move your notes outside the reference folder. |
| Images or embeds show "open in Notion" | Expected: media and embedded databases stay online-only. |

## Privacy and safety

The bridge only reads Notion. Tokens are stored using platform-native credential protection outside the vault. Never commit real source IDs, tokens, local configuration or generated notes. Generated reference copies may themselves contain private information; keep the vault out of this repository. Conflict detection and backups reduce risk but do not replace an independent tested backup. Comments, permissions, version history and embedded media are not fully mirrored.

## What has and hasn't been verified

| Check | Result |
| --- | --- |
| 56 offline unit tests, fresh clone, Linux (Fedora, Python 3.15) | Pass, Dec 11 2026 |
| 56 offline unit tests, fresh clone, macOS 27.3 (Apple silicon), Python 3.9.6 and 3.15.2 | Pass, Dec 11 2026 |
| End-to-end demo (14 checks), Linux and macOS | Pass, Dec 11 2026 |
| Privacy and secret scan of all files and commit history | No secrets, tokens or real Notion IDs found, Dec 11 2026 |
| macOS Keychain add/read/update with a disposable item (original private build) | Pass, Dec 4 2026 |
| Live sync against a real workspace in this public release | Not yet verified |
| Windows DPAPI and Task Scheduler on real hardware | Not yet verified |
| Every Notion block type | Not covered; unsupported blocks become links to Notion |

## Development transparency

I directed requirements, architecture decisions, integration, troubleshooting and QA, with substantial assistance from AI coding tools (Claude and ChatGPT/Codex), which wrote much of the code and tests. The public preview excludes private workspace configuration and data.

## License

MIT; see [LICENSE](LICENSE).
