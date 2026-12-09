#!/usr/bin/env python3
"""Windows and OneDrive installer for the read-only Notion to Obsidian bridge."""
from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

from bridge import load_release_config, BridgeError, Notion, checked_path, locked, now, read_json, sync, uid, validate_vault, write_json
from win_dpapi import DPAPI

APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "NotionObsidianBridgePreview"
CONFIG = APP_DIR / "config.json"
TOKEN = APP_DIR / "token.dpapi"
TASK_NAME = "Notion Obsidian Reference Preview Sync"
SOURCE = Path(__file__).resolve().parent


def confirm(prompt):
    return input(prompt + " [y/N]: ").strip().lower() in {"y", "yes"}


def choose_vault():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        selected = filedialog.askdirectory(title="Choose the Obsidian vault folder inside OneDrive")
        root.destroy()
    except Exception:
        selected = input("Paste the full path to the Obsidian vault folder inside OneDrive: ").strip().strip('"')
    if not selected:
        raise BridgeError("Vault selection was cancelled. Nothing was installed.")
    vault = validate_vault(selected)
    if "onedrive" not in str(vault).casefold():
        print("Warning: the selected path does not contain 'OneDrive':", vault)
        if not confirm("Use this folder anyway?"):
            raise BridgeError("Setup cancelled.")
    return vault


def save_token(token):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN.write_text(DPAPI().protect(token), encoding="ascii")


def load_token():
    try:
        return DPAPI().unprotect(TOKEN.read_text(encoding="ascii").strip())
    except FileNotFoundError:
        raise BridgeError("The protected Notion token is missing. Run Setup again.") from None


def task_loaded():
    return subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def pause():
    if task_loaded():
        result = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                                capture_output=True, text=True)
        if result.returncode:
            raise BridgeError("Windows did not remove the scheduled task. Open Task Scheduler and remove only '" + TASK_NAME + "'.")
    print("Automatic refresh is paused. Notes, configuration, backups, and the protected token remain.")


def enable():
    config = read_json(CONFIG)
    report = read_json(APP_DIR / "status.json", {})
    if report.get("result") != "success":
        raise BridgeError("Run Sync-Now successfully before enabling automatic refresh.")
    load_token()
    command = subprocess.list2cmdline([str(Path(sys.executable).resolve()), str(APP_DIR / "win_setup.py"), "sync"])
    result = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/TR", command,
                             "/SC", "HOURLY", "/MO", "1", "/F"],
                            capture_output=True, text=True)
    if result.returncode or not task_loaded():
        raise BridgeError("Windows did not create the hourly task. Manual Sync-Now remains available.")
    print("Hourly refresh is enabled for this Windows user. Check Status after the first scheduled run.")


def run_sync(dry_run=False):
    config = read_json(CONFIG)
    try:
        report = sync(config, APP_DIR, Notion(load_token(), config["api_version"]), dry_run=dry_run)
    except (BridgeError, OSError):
        previous = read_json(APP_DIR / "status.json", {})
        previous.update(last_attempt=now(), result="failed",
                        message="Refresh failed. Run Sync-Now for the diagnostic; published copies remain.")
        write_json(APP_DIR / "status.json", previous)
        raise
    print("Preview complete." if dry_run else "Refresh complete.")
    print("Selected records:", report.get("selected_records", 0))
    print("Files updated:", report.get("files_changed", 0))
    print("Conflicts:", len(report.get("conflicts", [])))
    return 2 if report.get("conflicts") else 0


def status():
    if not CONFIG.exists():
        print("Not installed. Run Setup.cmd first.")
        return
    config = read_json(CONFIG)
    report = read_json(APP_DIR / "status.json", {})
    print("Automatic schedule:", "Enabled" if task_loaded() else "Paused")
    print("Reference folder:", Path(config["vault_path"]) / config["output_folder"])
    print("Last successful refresh:", report.get("last_success") or "None yet")
    print("Last attempt:", report.get("last_attempt") or "None yet")
    print("Last result:", report.get("result") or "Not run")
    print("Records selected:", report.get("selected_records", 0))
    print("Conflicts:", len(report.get("conflicts", [])))
    if report.get("conflicts"):
        print("Proposed incoming copies:", APP_DIR / "Conflicts")
        for item in report["conflicts"]:
            print(" -", item)


def setup():
    print("Notion to Obsidian: read-only reference copies for a OneDrive vault")
    if task_loaded():
        raise BridgeError("Run Pause-Auto-Sync before rerunning Setup.")
    if CONFIG.exists():
        config = read_json(CONFIG)
        vault = validate_vault(config["vault_path"])
        print("Existing vault:", vault)
        if not confirm("Update this installation and replace its saved Notion token?"):
            return
    else:
        config = load_release_config(SOURCE)
        vault = choose_vault()
        config.update(vault_path=str(vault), install_id=str(uuid.uuid4()),
                      python_path=str(Path(sys.executable).resolve()))
        print("Selected vault:", vault)
        if not confirm("Is this the intended Obsidian vault in OneDrive?"):
            return
        if checked_path(vault, config["output_folder"]).exists():
            raise BridgeError("A Notion Reference folder already exists. Setup will not adopt or overwrite it.")
    print("Create a new internal Notion connection in your own workspace.")
    print("Grant Read content only; share just the configured databases and pages.")
    print("Do not paste the token into chat. Paste it into the hidden prompt below.")
    if not sys.stdin.isatty():
        raise BridgeError("Setup requires an interactive Command Prompt.")
    token = getpass.getpass("New read-only Notion token: ").strip()
    api = Notion(token, config["api_version"])
    print("Checking every configured source...")
    for source in config["data_sources"]:
        print("  Source:", source["folder"], flush=True)
        api.request("GET", "/data_sources/" + uid(source["id"]))
    for page in config["pages"]:
        print("  Page:", page["scope"], page["folder"], flush=True)
        api.page(page["id"])
    APP_DIR.mkdir(parents=True, exist_ok=True)
    with locked(APP_DIR):
        save_token(token)
        for name in ("bridge.py", "win_dpapi.py", "win_setup.py", "defaults.json"):
            shutil.copy2(SOURCE / name, APP_DIR / name)
        write_json(CONFIG, config)
    print("Access confirmed. Running the first complete refresh...")
    report = sync(config, APP_DIR, api)
    if report.get("result") != "success":
        print("Setup completed, but conflicts need attention. Automatic refresh was not enabled.")
        status()
        return
    print("First refresh completed:", report["selected_records"], "records.")
    print("Open Notion Reference / Start Here in Obsidian.")
    if confirm("Enable hourly refresh while this Windows account is signed in?"):
        enable()
    else:
        print("Manual mode. Run Sync-Now.cmd whenever you want a fresh reference copy.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["setup", "sync", "dry-run", "enable", "pause", "status"])
    args = parser.parse_args()
    if sys.platform != "win32":
        print("This installer must run on Windows. The bridge engine and tests are cross-platform.")
        return 1
    try:
        if args.command == "setup":
            setup()
        elif args.command in {"sync", "dry-run"}:
            return run_sync(args.command == "dry-run")
        elif args.command == "enable":
            enable()
        elif args.command == "pause":
            pause()
        else:
            status()
        return 0
    except (BridgeError, OSError) as exc:
        print("Stopped:", exc if isinstance(exc, BridgeError) else "local filesystem or permission failure; your existing files were preserved.")
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Cancelled.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
