# Notion–Obsidian Knowledge Bridge

A Python tool for exporting Notion pages and databases into local Markdown reference copies for Obsidian. Notion remains authoritative; this is a one-way mirror, not a complete backup or two-way sync.

**Status:** Tested source preview. The original implementation passed 56 offline tests on December 8, 2026. This release separates example configuration from private deployment data. Native setup and sustained live synchronization still require validation.

## Features

- Read-only Notion REST API requests, pagination and rate-limit handling.
- Markdown conversion, stable filenames, manifest tracking and repeatable exports.
- Preservation of local edits, conflict copies and backup protection.
- macOS Keychain and launchd; Windows DPAPI and Task Scheduler.
- Offline tests with synthetic API responses and temporary vaults.

## Architecture

Notion REST API → validated page and block fetch → Python renderer → manifest and conflict protection → local Obsidian reference Markdown.

## Requirements and quick start

Python 3.10 or newer; Python standard library only. The engine and offline tests can run on Linux, macOS and Windows; the native installers are platform-specific. Use a disposable Obsidian vault for initial live trials.

```bash
git clone https://github.com/wawhillock-cpu/notion-obsidian-bridge.git
cd notion-obsidian-bridge
python3 -m unittest -v test_bridge.py
```

Windows equivalent: `py -3 -m unittest -v test_bridge.py`.

The tests use no real credentials and make no live Notion calls. The expected original suite result is 56 tests passing.

### Configure your own workspace

1. Create a Notion internal connection with Read content only; share only the intended pages and data sources.
2. Copy `defaults.json` to `defaults.local.json` (ignored by Git). The tracked defaults contain synthetic UUIDs, not working Notion IDs.
3. In the local copy, replace example data sources and pages with your own IDs and folder names, remove unused examples, set `notion_home` to your Notion page URL, and keep the output folder separate from personal notes. New setup rejects synthetic IDs. The `api_version` is the version used by the original implementation; validate live API compatibility before trusting a deployment.
4. Run the appropriate platform installer, select an existing vault, and enter the token only at the hidden prompt. The release preview uses separate app storage and scheduling names from the original private deployment. Review the first sync before enabling automatic refresh.

| Action | macOS | Windows |
| --- | --- | --- |
| First setup | `python3 mac_setup.py setup` | `py -3 win_setup.py setup` |
| Preview | `python3 mac_setup.py dry-run` | `py -3 win_setup.py dry-run` |
| Manual sync | `python3 mac_setup.py sync` | `py -3 win_setup.py sync` |
| Status | `python3 mac_setup.py status` | `py -3 win_setup.py status` |
| Enable hourly refresh | `python3 mac_setup.py enable` | `py -3 win_setup.py enable` |
| Pause hourly refresh | `python3 mac_setup.py pause` | `py -3 win_setup.py pause` |

The initial setup performs a live refresh after access checks. Use a fresh test vault rather than an existing managed reference folder. No dedicated Linux installer is included.

## Privacy and safety

The bridge only reads Notion. Tokens are stored using platform-native credential protection outside the vault. Never commit real source IDs, tokens, local configuration or generated notes. Generated reference copies may themselves contain private information; keep the vault out of this repository. Conflict detection and backups reduce risk but do not replace an independent tested backup. Comments, permissions, version history and embedded media are not fully mirrored.

## Validation and limitations

The automated suite exercises pagination, rate limits, rendering, path traversal, conflicts, backup preservation and launch agent configuration using synthetic data. It does not validate actual Keychain/DPAPI, live API operation, every supported Notion block, or production scheduler operation. Native setup in this public preview and sustained real-world sync are not yet verified.

## Development transparency

I directed requirements, architecture decisions, integration, troubleshooting and QA with substantial assistance from AI coding tools. The public preview excludes private workspace configuration and data.

## License

MIT; see [LICENSE](LICENSE).
