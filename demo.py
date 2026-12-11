#!/usr/bin/env python3
"""Offline demo of the Notion-Obsidian Bridge using made-up data.

Runs the real sync engine (bridge.sync) against an in-memory, fictional Notion
workspace and a throwaway Obsidian vault. No network access, no Notion token,
no Keychain/DPAPI and no scheduler changes.

    python3 demo.py                 # run in a temporary folder, then clean up
    python3 demo.py --keep ./demo-vault   # keep the vault to open in Obsidian

The demo walks through four syncs and checks the result of each one, so it
also works as an end-to-end smoke test (exit code 0 = every check passed).
"""
from __future__ import annotations

import argparse
import copy
from pathlib import Path
import shutil
import sys
import tempfile
import uuid

import bridge as b


def fake_id(name):
    """Deterministic, obviously fake IDs. These are not real Notion objects."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "notion-obsidian-bridge-demo:" + name))


def rt(text, **annotations):
    return [{"type": "text", "plain_text": text, "text": {"content": text, "link": None},
             "annotations": annotations}]


def blk(name, kind, data=None, children=False):
    return {"id": fake_id("block:" + name), "type": kind, kind: data or {}, "has_children": children}


def db_row(name, title, scope, status, due, edited="2026-01-05T10:00:00Z", **flags):
    props = {"Name": {"type": "title", "title": rt(title)},
             "Scope": {"type": "select", "select": {"name": scope}},
             "Status": {"type": "status", "status": {"name": status}},
             "Due": {"type": "date", "date": {"start": due}},
             "Example": {"type": "checkbox", "checkbox": flags.get("example", False)}}
    return {"object": "page", "id": fake_id("page:" + name), "last_edited_time": edited,
            "properties": props}


class DemoWorkspace:
    """A fictional workspace for 'Maple Street Community Garden'.

    Implements only the read calls bridge.collect() makes, so the real
    renderer, safety checks and publisher all run unchanged.
    """

    def __init__(self):
        self.source_id = fake_id("data_source:projects")
        self.handbook_id = fake_id("page:handbook")
        self.child_id = fake_id("page:handbook-tools")
        rows = [
            db_row("beds", "Rebuild raised beds", "Work", "In progress", "2026-03-14"),
            db_row("compost", "Start a compost rota", "Personal & Other", "Not started", "2026-04-01"),
            db_row("template", "Project template", "Work", "Not started", "2026-01-01", example=True),
            db_row("old", "Winter seed swap", "Work", "Archived", "2025-12-01"),
        ]
        self.pages = {p["id"]: p for p in rows}
        self.source_rows = rows
        self.pages[self.handbook_id] = {
            "object": "page", "id": self.handbook_id, "last_edited_time": "2026-01-05T10:00:00Z",
            "properties": {"title": {"type": "title", "title": rt("Volunteer Handbook")}}}
        self.pages[self.child_id] = {
            "object": "page", "id": self.child_id, "last_edited_time": "2026-01-05T10:00:00Z",
            "properties": {"title": {"type": "title", "title": rt("Tool Shed Rules")}}}
        beds = fake_id("page:beds")
        self.blocks = {
            beds: [
                blk("beds-h", "heading_2", {"rich_text": rt("Plan")}),
                blk("beds-1", "to_do", {"checked": True, "rich_text": rt("Measure the six old beds")}),
                blk("beds-2", "to_do", {"checked": False, "rich_text": rt("Order cedar boards")}),
                blk("beds-3", "paragraph", {"rich_text": rt("Budget is approved; ") + rt("keep receipts", bold=True)}),
            ],
            fake_id("page:compost"): [
                blk("compost-1", "paragraph", {"rich_text": rt("Two volunteers per week, rotating Mondays.")}),
            ],
            self.handbook_id: [
                blk("hb-callout", "callout", {"rich_text": rt("Welcome! Read this before your first shift.")}),
                blk("hb-h", "heading_2", {"rich_text": rt("Opening checklist")}),
                blk("hb-1", "numbered_list_item", {"rich_text": rt("Unlock the gate")}),
                blk("hb-2", "numbered_list_item", {"rich_text": rt("Check the water butts")}),
                blk("hb-table", "table", {"table_width": 2, "has_column_header": True}, children=True),
                blk("hb-secret", "code", {"language": "ini",
                                          "rich_text": rt("wifi_name = GardenGuest\napi_key = demo-value-that-gets-redacted")}),
                blk("hb-link", "bookmark", {"url": "https://example.org/composting-guide", "caption": rt("Composting guide")}),
                blk("hb-photo", "image", {}),
                {"id": self.child_id, "type": "child_page", "child_page": {"title": "Tool Shed Rules"}, "has_children": True},
            ],
            fake_id("block:hb-table"): [
                {"id": fake_id("row:0"), "type": "table_row", "table_row": {"cells": [rt("Day"), rt("Lead")]}},
                {"id": fake_id("row:1"), "type": "table_row", "table_row": {"cells": [rt("Saturday"), rt("Sam (fictional)")]}},
            ],
            self.child_id: [
                blk("tools-1", "bulleted_list_item", {"rich_text": rt("Return every tool clean and dry.")}),
                blk("tools-2", "quote", {"rich_text": rt("A sharp spade is a safe spade.")}),
            ],
        }

    # --- the read-only surface bridge.collect() uses ---
    def request(self, method, path, payload=None):
        assert method == "GET" and path == "/data_sources/" + self.source_id
        return {"object": "data_source"}

    def rows(self, source_id):
        return copy.deepcopy(self.source_rows)

    def page(self, page_id):
        return copy.deepcopy(self.pages[page_id])

    def children(self, block_id):
        return copy.deepcopy(self.blocks.get(block_id, []))

    def expand_properties(self, page):
        return copy.deepcopy(page)

    # --- simulate someone editing in Notion ---
    def edit(self, name, new_paragraph, edited):
        page_id = fake_id("page:" + name)
        self.pages[page_id]["last_edited_time"] = edited
        for row in self.source_rows:
            if row["id"] == page_id:
                row["last_edited_time"] = edited
        self.blocks[page_id].append(blk(name + "-" + edited, "paragraph", {"rich_text": rt(new_paragraph)}))


def check(condition, message):
    print(("  PASS  " if condition else "  FAIL  ") + message)
    if not condition:
        raise SystemExit(1)


def notes(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.md"))


def run(base):
    vault = base / "Demo Vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "My own note.md").write_text("Personal notes stay outside the reference folder.\n", encoding="utf-8")
    state = base / "bridge-state"
    api = DemoWorkspace()
    config = {
        "vault_path": str(vault), "output_folder": "Notion Reference", "install_id": "demo-install",
        "data_sources": [{"id": api.source_id, "folder": "Projects"}],
        "pages": [{"id": api.handbook_id, "folder": "Handbook", "scope": "Personal", "recursive": True}],
        "max_pages": 50, "max_blocks": 1000, "notion_home": "https://www.notion.so/",
    }
    ref = vault / "Notion Reference"

    print("\n1) Dry run: read and render everything, write nothing")
    result = b.sync(config, state, api, dry_run=True)
    check(result["selected_records"] == 4, "4 records selected (template and archived rows skipped)")
    check(not ref.exists(), "nothing written to the vault during a dry run")

    print("\n2) First sync into an empty vault")
    result = b.sync(config, state, api)
    files = notes(ref)
    check(result["result"] == "success", "sync reported success")
    check(len(files) == 6, f"{len(files)} notes written: 4 records + Start Here + Sync Status")
    handbook = next(ref.rglob("Volunteer-Handbook--*.md")).read_text(encoding="utf-8")
    check("[REDACTED]" in handbook and "demo-value-that-gets-redacted" not in handbook,
          "credential-looking line in a code block was redacted")
    check("Tool-Shed-Rules" in handbook, "child page link rewritten to the local reference copy")
    check(result["offline_omissions"] == ["image"], "image left as a link to Notion and reported")
    check((vault / "My own note.md").exists(), "your own notes outside the reference folder untouched")

    print("\n3) Sync again with no changes in Notion")
    result = b.sync(config, state, api)
    check(result["files_changed"] == 0, "0 content files changed (repeatable, no churn)")

    print("\n4) Someone edits a page in Notion")
    api.edit("compost", "Update: rota now starts in March.", "2026-01-06T09:00:00Z")
    result = b.sync(config, state, api)
    compost = next(ref.rglob("Start-a-compost-rota--*.md"))
    check("rota now starts in March" in compost.read_text(encoding="utf-8"), "reference copy updated")
    check(any((state / "Backups").iterdir()), "previous version kept in the backup folder")

    print("\n5) You edit a reference note locally, then it changes in Notion too")
    beds = next(ref.rglob("Rebuild-raised-beds--*.md"))
    beds.write_text(beds.read_text(encoding="utf-8") + "\nMy local note - do not lose this.\n", encoding="utf-8")
    api.edit("beds", "Boards delivered.", "2026-01-07T09:00:00Z")
    result = b.sync(config, state, api)
    check("My local note - do not lose this." in beds.read_text(encoding="utf-8"), "local edit preserved, not overwritten")
    check(result["result"] == "attention-needed" and len(result["conflicts"]) == 1, "conflict reported in Sync Status")
    check(any((state / "Conflicts").iterdir()), "Notion's new version saved separately for review")

    print("\nGenerated reference folder:")
    for name in notes(ref):
        print("  " + name)
    print("\nSample note (Volunteer Handbook):\n")
    print("\n".join("  | " + line for line in handbook.splitlines()))
    return vault


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", metavar="DIR", help="write the demo vault here and keep it (folder must not exist)")
    args = parser.parse_args()
    print("Notion-Obsidian Bridge offline demo - fictional data, no network, no credentials")
    if args.keep:
        base = Path(args.keep).expanduser().resolve()
        if base.exists():
            raise SystemExit(f"{base} already exists; choose a new folder.")
        base.mkdir(parents=True)
        vault = run(base)
        print(f"\nAll checks passed. Open this folder as a vault in Obsidian: {vault}")
    else:
        base = Path(tempfile.mkdtemp(prefix="bridge-demo-"))
        try:
            run(base)
        finally:
            shutil.rmtree(base, ignore_errors=True)
        print("\nAll checks passed. Temporary demo files removed (use --keep DIR to inspect them).")


if __name__ == "__main__":
    try:
        main()
    except b.BridgeError as exc:
        print("Bridge error:", exc, file=sys.stderr)
        sys.exit(1)
