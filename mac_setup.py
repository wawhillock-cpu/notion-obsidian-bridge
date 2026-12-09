#!/usr/bin/env python3
"""Interactive Mac installer and launchd controls. No Apple/iCloud login handling."""
from __future__ import annotations
import argparse
import getpass
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import uuid

from bridge import load_release_config, BridgeError, Notion, atomic_bytes, checked_path, locked, now, read_json, sync, uid, validate_vault, write_json
from mac_keychain import Keychain

APP_DIR = Path.home() / "Library" / "Application Support" / "NotionObsidianBridgePreview"
LABEL = "org.notion-obsidian-bridge.reference-preview"
CONFIG = APP_DIR / "config.json"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
SOURCE = Path(__file__).resolve().parent


def confirm(prompt):
    return input(prompt + " [y/N]: ").strip().lower() in {"y", "yes"}


def choose_vault():
    script = 'POSIX path of (choose folder with prompt "Choose your existing vault INSIDE iCloud Drive → Obsidian. Do not select the parent Obsidian folder.")'
    result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True)
    if result.returncode:
        raise BridgeError("Vault selection cancelled or not permitted. No setup was completed.")
    return validate_vault(result.stdout.strip())


def make_plist(python, app_dir, interval=3600):
    if not 900 <= interval <= 86400:
        raise BridgeError("Automatic interval must be between 15 minutes and 24 hours.")
    return {"Label": LABEL,
            "ProgramArguments": [str(python), str(app_dir / "mac_setup.py"), "sync"],
            "WorkingDirectory": str(app_dir), "RunAtLoad": True,
            "StartInterval": interval, "ProcessType": "Background", "Umask": 0o077,
            "StandardOutPath": str(app_dir / "launcher.log"),
            "StandardErrorPath": str(app_dir / "launcher-error.log")}


def launch_target():
    return "gui/" + str(os.getuid())


def loaded():
    return subprocess.run(["/bin/launchctl", "print", launch_target() + "/" + LABEL],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def pause():
    if loaded():
        result = subprocess.run(["/bin/launchctl", "bootout", launch_target() + "/" + LABEL], capture_output=True)
        if result.returncode:
            raise BridgeError("macOS did not stop the agent. Check Login Items or launchctl before changing the install.")
    if PLIST.exists():
        if PLIST.is_symlink():
            raise BridgeError("Unexpected LaunchAgent symlink; stopped.")
        # Keep a recoverable copy, but remove it from LaunchAgents so next login remains paused.
        destination = APP_DIR / ("paused-agent-" + uuid.uuid4().hex[:10] + ".plist")
        shutil.move(str(PLIST), str(destination))
    if loaded():
        raise BridgeError("Agent still appears loaded. Pause was not verified.")
    print("Automatic refresh is paused. Your notes, backups, configuration and Keychain token are untouched.")


def enable():
    config = read_json(CONFIG)
    status = read_json(APP_DIR / "status.json", {})
    if status.get("result") != "success":
        raise BridgeError("Run Sync-Now successfully and resolve conflicts before enabling automatic refresh.")
    if loaded():
        print("Hourly refresh is already loaded.")
        return
    # Fail early on a locked or denied Keychain rather than create a broken schedule.
    Keychain().get()
    if PLIST.exists():
        raise BridgeError("An existing schedule file is present. Run Pause-Auto-Sync before re-enabling it.")
    data = make_plist(Path(sys.executable).resolve(), APP_DIR, config["interval_seconds"])
    atomic_bytes(PLIST, plistlib.dumps(data))
    result = subprocess.run(["/bin/launchctl", "bootstrap", launch_target(), str(PLIST)], capture_output=True)
    if result.returncode or not loaded():
        pause()
        raise BridgeError("macOS did not load the hourly schedule. Manual sync remains available.")
    print("Hourly refresh is loaded, with an immediate launch requested. It runs only while your Mac session is logged in and available.")
    print("This confirms the scheduler loaded, not that a background refresh has finished. Check Status after its first run.")


def run_sync(dry_run=False):
    config = read_json(CONFIG)
    try:
        token = Keychain().get()
        report = sync(config, APP_DIR, Notion(token, config["api_version"]), dry_run=dry_run)
    except (BridgeError, OSError):
        # Never echo source contents, credentials, or raw server messages to launchd logs.
        previous = read_json(APP_DIR / "status.json", {})
        previous.update(last_attempt=now(), result="failed", message="Refresh failed. Run Sync-Now for the safe diagnostic; last published copies remain available.")
        write_json(APP_DIR / "status.json", previous)
        raise
    if dry_run:
        print("Preview complete. No reference files were written.")
    else:
        print("Refresh complete." if report.get("result") == "success" else "Refresh needs attention.")
        print("Content files updated:", report.get("files_changed", 0))
        print("Last fully successful refresh:", report.get("last_success") or "None yet")
    print("Selected records:", report.get("selected_records", 0))
    if report.get("conflicts"):
        print("Local edits or missing files were preserved. Check Status; proposed copies are in the Mac's application-support Conflicts folder.")
        return 2
    return 0


def status():
    if not CONFIG.exists():
        print("Not installed. Run Setup.command first.")
        return
    config = read_json(CONFIG)
    report = read_json(APP_DIR / "status.json", {})
    print("Automatic schedule loaded:", "Yes" if loaded() else "No")
    print("Reference folder:", Path(config["vault_path"]) / config["output_folder"])
    print("Last successful refresh:", report.get("last_success") or "None yet")
    print("Last attempt:", report.get("last_attempt") or "None yet")
    print("Last result:", report.get("result") or "Not run")
    print("Records selected:", report.get("selected_records", 0))
    print("Conflicts:", len(report.get("conflicts", [])))
    if report.get("conflicts"):
        print("Proposed Notion versions:", APP_DIR / "Conflicts")
        print("Preserved files:")
        for item in report["conflicts"]:
            print(" -", item)
    if report.get("offline_omissions"):
        print("Online-only block types:", ", ".join(report["offline_omissions"]))


def setup():
    print("Notion → Obsidian: one-way reference copies")
    print("This will install files in your Mac's Application Support folder and write only inside a dedicated Notion Reference folder in your vault.")
    print("It does not edit Notion, request your Apple password, or move your existing notes.")
    if loaded():
        raise BridgeError("Pause automatic sync before rerunning setup.")
    if APP_DIR.is_symlink():
        raise BridgeError("Unexpected install-folder symlink.")
    if CONFIG.exists():
        config = read_json(CONFIG)
        vault = validate_vault(config["vault_path"])
        print("Existing vault:", vault)
        if not confirm("Update this existing installation and replace its saved Notion token?"):
            return
    else:
        config = load_release_config(SOURCE)
        vault = choose_vault()
        config.update(vault_path=str(vault), install_id=str(uuid.uuid4()))
        print("Selected vault:", vault)
        if not confirm("Is this your intended iCloud Obsidian vault?"):
            return
        output = checked_path(vault, config["output_folder"])
        if output.exists():
            raise BridgeError("A Notion Reference folder already exists. Setup will not adopt or overwrite it. Ask for help choosing a separate destination.")
    print("Create a new internal Notion connection in your own workspace.")
    print("Grant Read content only; share just the configured databases and pages.")
    print("Use the official Notion connection settings; do not use any credential previously pasted in chat.")
    print("Paste the new token below. Input is hidden and goes only into this Mac's Keychain.")
    if not sys.stdin.isatty():
        raise BridgeError("Setup needs an interactive Terminal; credentials will not be read from redirected input.")
    token = getpass.getpass("New read-only Notion token: ").strip()
    api = Notion(token, config["api_version"])
    print("Checking access to every configured original source and reference page...")
    for source in config["data_sources"]:
        print("  Checking source:", source["folder"], flush=True)
        api.request("GET", "/data_sources/" + uid(source["id"]))
    for page in config["pages"]:
        print("  Checking page:", page["scope"], page["folder"], flush=True)
        api.page(page["id"])
    APP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(APP_DIR, 0o700)
    with locked(APP_DIR):
        Keychain().set(token)
        for name in ("bridge.py", "mac_keychain.py", "mac_setup.py", "defaults.json"):
            target = checked_path(APP_DIR, name)
            if (SOURCE / name).resolve() != target.resolve():
                atomic_bytes(target, (SOURCE / name).read_bytes())
        write_json(CONFIG, config)
    print("Access checked. Running the first complete refresh; this can take several minutes...")
    report = sync(config, APP_DIR, api)
    if report.get("result") != "success":
        print("Setup completed, but local conflicts need attention. Automatic refresh was NOT enabled.")
        status()
        return
    print("First refresh completed:", report["selected_records"], "records.")
    print("In Obsidian, open Notion Reference / Start Here.")
    if confirm("Enable an automatic refresh every hour while this Mac is logged in?"):
        enable()
    else:
        print("Manual mode. Run Sync-Now.command whenever you want an updated reference copy.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["setup", "sync", "dry-run", "enable", "pause", "status"])
    args = parser.parse_args()
    if sys.platform != "darwin":
        print("Mac installation and Keychain actions must run on macOS. Tests are cross-platform.")
        return 1
    os.umask(0o077)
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
        if isinstance(exc, BridgeError):
            print("Stopped:", exc)
        else:
            print("Stopped: local filesystem/permission failure. No permissions were bypassed. Check iCloud availability and macOS access prompts.")
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Cancelled. No permissions were bypassed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
