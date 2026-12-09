# Notion–Obsidian Knowledge Bridge

A cross-platform Python export tool for creating read-only local Markdown reference copies of Notion pages and databases in Obsidian. Designed to provide persistent context for humans and AI agents while keeping Notion authoritative.

**Status:** Tested prototype — 56/56 automated offline tests passed on December 8, 2026.

**Publication note:** This repository currently contains project documentation only. Source code and runnable setup files are not yet publicly released; the commands below document the existing local implementation, not an installable public release.

## Why This Exists

Notion provides structured tracking; Obsidian and local Markdown provide searchable offline reference material. The bridge eliminates repeated manual exports without claiming two-way synchronization or complete backup coverage.

## Key Features

- Read-only Notion API access, pagination and rate-limit handling.
- State tracking, stable filenames, repeatable exports and Markdown conversion.
- Conflict detection, backup protection and preservation of local edits.
- macOS Keychain and launchd support; Windows DPAPI and Task Scheduler support in the implementation.
- Offline unittest suite covering synthetic API responses, paths, manifests, conflicts, rate limits, safety checks and scheduler configuration.

## Architecture

```text
Notion pages and databases (read-only REST API)
                    |
          Pagination and validation
                    |
        Python bridge / Markdown renderer
                    |
      Local manifest, conflict and backup logic
                    |
          Obsidian reference Markdown
                    |
             Human and AI workflows
```

## Tech Stack

Python 3.10+, standard-library HTTP and JSON handling, Notion REST API, Markdown, macOS Keychain, launchd, Windows DPAPI, Windows Task Scheduler, unittest.

## Setup and Verification (existing local implementation)

The following files exist in the private working implementation. They are not available in this documentation-only repository yet.

1. Install Python 3.10 or newer.
2. Create a read-only Notion integration and share only the intended pages/databases.
3. Run `Setup.command` on macOS or `Setup.cmd` on Windows. Select the intended Obsidian vault and enter the token through the setup prompt. Never commit credentials or private workspace configuration.

Run the offline suite from the local project directory:

```bash
python3 -m unittest -v test_bridge.py
```

Observed result: 56 tests passed on Linux on December 8, 2026. The core and offline tests are cross-platform; OS-native setup commands must run on the corresponding operating system.

macOS:
```bash
python3 mac_setup.py dry-run
python3 mac_setup.py sync
python3 mac_setup.py status
```

Windows:
```powershell
py -3 win_setup.py dry-run
py -3 win_setup.py sync
py -3 win_setup.py status
```

Hourly refresh can be enabled through the corresponding Enable-Auto-Sync launcher. Check status after the first scheduled run.

## Security and Data Hygiene

- Read-only Notion access scoped to explicitly shared content.
- OS-native credential storage outside the vault.
- Preserve locally edited generated files; retain incoming conflicting copies separately.
- Keep private records, live configuration, tokens and personal identifiers out of public releases.
- Not a complete backup: attachments, comments, permissions and version history remain in Notion.

## Validation and Roadmap

Verified: 56 offline tests passing; core cross-platform compatibility tests; separate macOS Keychain and launchd checks. Offline tests are not proof of unattended live sync or native Windows installation.

Before public source release: sanitize defaults and examples, review source provenance and licensing, verify a fresh checkout, validate platform-specific setup and sustained live synchronization. No public source-code license has been selected.

## How This Was Built

I directed requirements, architecture decisions, security constraints, integration, troubleshooting and QA using AI coding assistants (Claude Code and ChatGPT/Codex). The implementation includes substantial AI-assisted development.
