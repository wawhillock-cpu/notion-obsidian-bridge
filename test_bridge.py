"""Offline tests. Never contact Notion, iCloud, Keychain or launchd."""
import copy
import io
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import uuid

import bridge as b
import mac_setup as m


def ident(n):
    return str(uuid.UUID(int=n))


def rt(text, **annotations):
    return [{"type": "text", "plain_text": text, "text": {"content": text, "link": None}, "annotations": annotations}]


def page(n=1, title="A Note", scope="Personal & Other", **extra):
    p = {"object": "page", "id": ident(n), "last_edited_time": "2026-09-19T12:00:00Z",
         "properties": {"Name": {"type": "title", "title": rt(title)},
                        "Scope": {"type": "select", "select": {"name": scope}},
                        "Example": {"type": "checkbox", "checkbox": False}}}
    p.update(extra)
    return p


def block(n, kind, data=None, children=False):
    return {"id": ident(n), "type": kind, kind: data or {}, "has_children": children}


class FakeApi:
    def __init__(self, pages=None, rows=None, blocks=None):
        self.pages = pages or {ident(1): page()}
        self.source_rows = rows if rows is not None else list(self.pages.values())
        self.child_blocks = blocks or {}
        self.calls = []
        self.fail = None

    def request(self, method, path, payload=None):
        self.calls.append((method, path))
        if self.fail == "source":
            raise b.BridgeError("Source unavailable")
        return {"object": "data_source"}

    def rows(self, source_id):
        return copy.deepcopy(self.source_rows)

    def page(self, page_id):
        if self.fail == page_id:
            raise b.BridgeError("Page unavailable")
        return copy.deepcopy(self.pages[page_id])

    def children(self, block_id):
        if self.fail == block_id:
            raise b.BridgeError("Blocks unavailable")
        return copy.deepcopy(self.child_blocks.get(block_id, []))

    def expand_properties(self, p):
        return copy.deepcopy(p)


class FakeResponse(io.BytesIO):
    def __init__(self, value):
        super().__init__(json.dumps(value).encode())


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item)


class ClientTests(unittest.TestCase):
    def test_read_only_endpoint_allowlist(self):
        client = b.Notion("test-token", opener=FakeOpener([]))
        for method, path in [("PATCH", "/pages/" + ident(1)), ("DELETE", "/blocks/" + ident(1)),
                             ("POST", "/pages"), ("GET", "https://evil.invalid"), ("GET", "/users/me")]:
            with self.assertRaises(b.BridgeError):
                client.request(method, path)

    def test_pagination_uses_every_page(self):
        opener = FakeOpener([{"results": [1], "has_more": True, "next_cursor": "next"},
                             {"results": [2], "has_more": False}])
        api = b.Notion("test-token", opener=opener, sleep=lambda _: None)
        self.assertEqual(list(api.paginate("POST", "/data_sources/" + ident(2) + "/query")), [1, 2])
        self.assertEqual(json.loads(opener.requests[1].data)["start_cursor"], "next")
        self.assertEqual(opener.requests[0].get_header("Notion-version"), "2026-03-11")

    def test_children_pagination_uses_get_query(self):
        opener = FakeOpener([{"results": [1], "has_more": True, "next_cursor": "a/b"},
                             {"results": [], "has_more": False}])
        api = b.Notion("test-token", opener=opener, sleep=lambda _: None)
        self.assertEqual(api.children(ident(2)), [1])
        self.assertIn("start_cursor=a%2Fb", opener.requests[1].full_url)

    def test_repeated_cursor_is_error(self):
        opener = FakeOpener([{"results": [], "has_more": True, "next_cursor": "a"}] * 2)
        api = b.Notion("test-token", opener=opener, sleep=lambda _: None)
        with self.assertRaisesRegex(b.BridgeError, "cursor"):
            api.children(ident(1))

    def test_missing_cursor_is_error(self):
        opener = FakeOpener([{"results": [], "has_more": True}])
        with self.assertRaises(b.BridgeError):
            b.Notion("test-token", opener=opener, sleep=lambda _: None).children(ident(1))

    def test_missing_pagination_flag_is_error(self):
        opener = FakeOpener([{"results": []}])
        with self.assertRaisesRegex(b.BridgeError, "incomplete"):
            b.Notion("test-token", opener=opener, sleep=lambda _: None).children(ident(1))

    def test_non_object_response_is_error(self):
        opener = FakeOpener([[]])
        with self.assertRaisesRegex(b.BridgeError, "response shape"):
            b.Notion("test-token", opener=opener, sleep=lambda _: None).page(ident(1))

    def test_429_respects_retry_after(self):
        sleeps = []
        opener = FakeOpener([HTTPError("", 429, "", {"Retry-After": "4"}, None), {"object": "page"}])
        api = b.Notion("test-token", opener=opener, sleep=sleeps.append)
        self.assertEqual(api.page(ident(1))["object"], "page")
        self.assertTrue(any(n >= 4 for n in sleeps))

    def test_long_retry_stops_for_later(self):
        opener = FakeOpener([HTTPError("", 429, "", {"Retry-After": "900"}, None)])
        with self.assertRaisesRegex(b.BridgeError, "cooldown"):
            b.Notion("test-token", opener=opener, sleep=lambda _: None).page(ident(1))

    def test_auth_error_no_retry_no_token(self):
        opener = FakeOpener([HTTPError("", 401, "sensitive-server-message", {}, None)])
        with self.assertRaises(b.BridgeError) as result:
            b.Notion("private-test-token", opener=opener, sleep=lambda _: None).page(ident(1))
        self.assertNotIn("private-test-token", str(result.exception))
        self.assertNotIn("sensitive-server-message", str(result.exception))
        self.assertEqual(len(opener.requests), 1)

    def test_relation_property_pagination(self):
        p = page()
        p["properties"]["Related"] = {"id": "abc%3F", "type": "relation", "relation": [], "has_more": True}
        opener = FakeOpener([{"results": [{"relation": {"id": ident(2)}}], "has_more": True, "next_cursor": "next"},
                             {"results": [{"relation": {"id": ident(3)}}], "has_more": False}])
        api = b.Notion("test-token", opener=opener, sleep=lambda _: None)
        result = api.expand_properties(p)["properties"]["Related"]
        self.assertEqual(len(result["relation"]), 2)
        self.assertFalse(result["has_more"])
        self.assertIn("abc%3F", opener.requests[0].full_url)

    def test_redirect_refused(self):
        with self.assertRaises(b.BridgeError):
            b.NoRedirects().redirect_request(None, None, 302, "", {}, "https://evil.invalid")

    def test_incomplete_property_items_are_not_silently_skipped(self):
        p = page()
        p["properties"]["Related"] = {"id": "test", "type": "relation", "relation": [], "has_more": True}
        opener = FakeOpener([{"results": [{"unexpected": 1}], "has_more": False}])
        with self.assertRaisesRegex(b.BridgeError, "incomplete"):
            b.Notion("test-token", opener=opener, sleep=lambda _: None).expand_properties(p)


class RendererTests(unittest.TestCase):
    def test_markdown_and_task(self):
        renderer = b.Renderer(FakeApi())
        result = renderer.blocks([block(10, "heading_1", {"rich_text": rt("Heading")}),
                                  block(11, "to_do", {"checked": True, "rich_text": rt("Check output")})], "https://www.notion.so/a")
        self.assertIn("## Heading", result)
        self.assertIn("- [x] Check output", result)

    def test_nested_list(self):
        api = FakeApi(blocks={ident(10): [block(11, "paragraph", {"rich_text": rt("nested")})]})
        result = b.Renderer(api).blocks([block(10, "bulleted_list_item", {"rich_text": rt("parent")}, True)], "https://www.notion.so/a")
        self.assertIn("    nested", result)

    def test_mermaid_and_code_fences(self):
        code = 'flowchart TD\nA["Start"] --> B["End"]\n```'
        result = b.Renderer(FakeApi()).blocks([block(10, "code", {"language": "mermaid", "rich_text": rt(code)})], "https://www.notion.so/a")
        self.assertTrue(result.startswith("````mermaid"))
        self.assertIn(code, result)

    def test_table_escapes_pipes_and_preserves_first_row(self):
        api = FakeApi(blocks={ident(10): [block(11, "table_row", {"cells": [rt("one|two"), rt("a\nb")]})]})
        result = b.Renderer(api).blocks([block(10, "table", {"has_column_header": False}, True)], "https://www.notion.so/a")
        self.assertIn("Column 1", result)
        self.assertIn(r"one\|two", result)
        self.assertIn("a<br>b", result)

    def test_media_never_downloaded_or_signed_url_embedded(self):
        r = b.Renderer(FakeApi())
        result = r.blocks([block(10, "image", {"type": "file", "file": {"url": "https://somewhere.invalid/?token=PRIVATE"}})], "https://www.notion.so/a")
        self.assertNotIn("PRIVATE", result)
        self.assertIn("not copied offline", result)
        self.assertIn("image", r.warnings)

    def test_synced_block_cycle_fails(self):
        p = block(10, "synced_block", {"synced_from": {"block_id": ident(10)}}, True)
        with self.assertRaisesRegex(b.BridgeError, "Cyclic"):
            b.Renderer(FakeApi(blocks={ident(10): [p]})).blocks([p], "https://www.notion.so/a")

    def test_block_limit_fails(self):
        with self.assertRaisesRegex(b.BridgeError, "limit"):
            b.Renderer(FakeApi(), limit=0).blocks([block(10, "paragraph")], "https://www.notion.so/a")

    def test_redaction(self):
        # Synthetic fixtures only; no real credentials in the package.
        sample = "password: dummy-secret\nntn_" + "x" * 25 + "\nnvapi-" + "y" * 25
        result = b.redact(sample)
        self.assertNotIn("dummy-secret", result)
        self.assertNotIn("x" * 25, result)
        self.assertNotIn("y" * 25, result)

    def test_unsafe_links_are_not_rendered(self):
        self.assertEqual(b.safe_link("javascript:alert(1)"), "")
        self.assertEqual(b.safe_link("https://example.com/?token=private"), "")
        self.assertIn("%28", b.safe_link("https://example.com/a(b)"))

    def test_yaml_title_cannot_inject_properties(self):
        result = b.snapshot(page(title='Name\n---\nevil: true'), "body", "Personal", "Notes")
        self.assertIn('"Name\\n---\\nevil: true"', result)

    def test_sensitive_title_redaction_keeps_valid_serialized_frontmatter(self):
        result = b.snapshot(page(title="password: dummy-secret"), "body", "Personal", "Notes")
        self.assertNotIn("dummy-secret", result)
        front = result.split("---\n", 2)[1]
        props = {key: json.loads(value) for key, value in (line.split(": ", 1) for line in front.splitlines())}
        self.assertEqual(props["title"], "password: [REDACTED]")


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.vault = self.base / "Vault"
        self.vault.mkdir()
        (self.vault / ".obsidian").mkdir()
        self.state = self.base / "State"
        self.config = {"vault_path": str(self.vault), "output_folder": "Notion Reference",
                       "install_id": ident(9), "notion_home": "https://www.notion.so/" + ident(99).replace("-", ""),
                       "data_sources": [{"id": ident(100), "folder": "Notes"}], "pages": []}
        self.api = FakeApi(blocks={ident(1): [block(10, "paragraph", {"rich_text": rt("version one")})]})

    def run_export(self, **kwargs):
        return b.sync(self.config, self.state, self.api, **kwargs)

    def managed_path(self, key=ident(1)):
        manifest = b.read_json(self.state / "manifest.json")
        return self.vault / "Notion Reference" / manifest["files"][key]["path"]

    def test_export_and_idempotent_content(self):
        result = self.run_export()
        path = self.managed_path()
        content, timestamp = path.read_bytes(), path.stat().st_mtime_ns
        self.run_export()
        self.assertEqual(content, path.read_bytes())
        self.assertEqual(timestamp, path.stat().st_mtime_ns)
        self.assertEqual(result["selected_records"], 1)

    def test_renaming_remote_note_does_not_duplicate_file(self):
        self.run_export()
        old_path = self.managed_path()
        self.api.pages[ident(1)]["properties"]["Name"]["title"] = rt("A new title")
        self.api.source_rows = list(self.api.pages.values())
        self.run_export()
        self.assertEqual(old_path, self.managed_path())
        self.assertIn("A new title", old_path.read_text())

    def test_changed_remote_saves_previous_version(self):
        self.run_export()
        old = self.managed_path().read_bytes()
        self.api.child_blocks[ident(1)] = [block(10, "paragraph", {"rich_text": rt("version two")})]
        self.run_export()
        self.assertIn("version two", self.managed_path().read_text())
        self.assertEqual((self.state / "Backups" / (b.digest(old) + ".md")).read_bytes(), old)

    def test_local_edit_preserved_and_proposed_update_saved(self):
        self.run_export()
        path = self.managed_path()
        path.write_text("My local addition", encoding="utf-8")
        result = self.run_export()
        self.assertEqual(path.read_text(), "My local addition")
        self.assertEqual(result["result"], "attention-needed")
        self.assertTrue((self.state / "Conflicts" / (ident(1) + ".md")).exists())

    def test_local_deleted_file_not_silently_recreated(self):
        self.run_export()
        path = self.managed_path()
        path.unlink()
        result = self.run_export()
        self.assertFalse(path.exists())
        self.assertTrue(result["conflicts"])

    def test_absent_source_record_never_deleted(self):
        self.run_export()
        path = self.managed_path()
        self.api.source_rows = []
        result = self.run_export()
        self.assertTrue(path.exists())
        self.assertEqual(result["retained_older_copies"], 1)

    def test_failure_does_not_replace_prior_copies(self):
        self.run_export()
        original = self.managed_path().read_bytes()
        self.api.fail = ident(1)
        with self.assertRaises(b.BridgeError):
            self.run_export()
        self.assertEqual(original, self.managed_path().read_bytes())

    def test_first_failed_fetch_creates_no_export_folder(self):
        self.api.fail = "source"
        with self.assertRaises(b.BridgeError):
            self.run_export()
        self.assertFalse((self.vault / "Notion Reference").exists())

    def test_dry_run_writes_no_export_files(self):
        result = self.run_export(dry_run=True)
        self.assertEqual(result["result"], "dry-run")
        self.assertFalse((self.vault / "Notion Reference").exists())
        self.assertFalse((self.state / "manifest.json").exists())

    def test_existing_unknown_folder_not_adopted(self):
        output = self.vault / "Notion Reference"
        output.mkdir()
        (output / "keep.md").write_text("Original")
        with self.assertRaises(b.BridgeError):
            self.run_export()
        self.assertEqual((output / "keep.md").read_text(), "Original")

    def test_unknown_folder_appearing_during_download_not_adopted(self):
        publisher = b.Publisher(self.config, self.state)
        publisher.root.mkdir()
        with self.assertRaises(b.BridgeError):
            publisher.initialize()
        self.assertFalse(publisher.marker.exists())

    def test_folder_disappearing_during_download_not_recreated(self):
        self.run_export()
        publisher = b.Publisher(self.config, self.state)
        publisher.root.rename(self.vault / "Moved by user")
        with self.assertRaisesRegex(b.BridgeError, "disappeared"):
            publisher.initialize()
        self.assertFalse(publisher.root.exists())

    def test_owner_change_during_download_stops_publish(self):
        self.run_export()
        publisher = b.Publisher(self.config, self.state)
        original = self.managed_path().read_bytes()
        b.write_json(publisher.marker, {"install_id": ident(999)})
        with self.assertRaisesRegex(b.BridgeError, "another installation"):
            publisher.put(ident(1), publisher.manifest["files"][ident(1)]["path"], "replacement")
        self.assertEqual(self.managed_path().read_bytes(), original)

    def test_corrupt_manifest_shape_fails_closed(self):
        b.write_json(self.state / "manifest.json", [])
        with self.assertRaisesRegex(b.BridgeError, "Manifest is damaged"):
            self.run_export()
        self.assertFalse((self.vault / "Notion Reference").exists())

    def test_corrupt_manifest_entry_fails_closed(self):
        b.write_json(self.state / "manifest.json", {"install_id": ident(9), "files": {ident(1): {"path": "a.md"}}})
        with self.assertRaisesRegex(b.BridgeError, "Manifest entry is damaged"):
            self.run_export()

    def test_duplicate_manifest_paths_refused_case_insensitively(self):
        self.run_export()
        manifest = b.read_json(self.state / "manifest.json")
        manifest["files"][ident(2)] = dict(manifest["files"][ident(1)])
        manifest["files"][ident(2)]["path"] = manifest["files"][ident(1)]["path"].upper()
        b.write_json(self.state / "manifest.json", manifest)
        with self.assertRaisesRegex(b.BridgeError, "paths conflict"):
            self.run_export()

    def test_symlink_refused(self):
        (self.vault / "Notion Reference").symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(b.BridgeError):
            self.run_export()

    def test_symlink_child_refused(self):
        self.run_export()
        outside = self.base / "Outside"
        outside.mkdir()
        path = self.managed_path()
        path.unlink()
        path.symlink_to(outside / "secret.md")
        with self.assertRaises(b.BridgeError):
            self.run_export()
        self.assertFalse((outside / "secret.md").exists())

    def test_path_traversal_refused(self):
        self.config["output_folder"] = "../Outside"
        with self.assertRaises(b.BridgeError):
            self.run_export()

    def test_template_and_example_and_archived_excluded(self):
        p2, p3, p4 = page(2), page(3), page(4, in_trash=True)
        p2["properties"]["Template"] = {"type": "checkbox", "checkbox": True}
        p3["properties"]["Example"]["checkbox"] = True
        self.api.source_rows += [p2, p3, p4]
        self.assertEqual(self.run_export()["selected_records"], 1)

    def test_scope_separation_and_no_guessing(self):
        self.api.pages.update({ident(2): page(2, scope="Work"), ident(3): page(3, scope="Unknown")})
        self.api.source_rows = list(self.api.pages.values())
        self.run_export()
        self.assertIn("/Work/", self.managed_path(ident(2)).as_posix())
        self.assertIn("/Unsorted/", self.managed_path(ident(3)).as_posix())

    def test_internal_links_are_local_original_link_stays_online(self):
        self.api.pages[ident(2)] = page(2, title="Second")
        self.api.pages[ident(1)]["properties"]["Related"] = {"type": "relation", "relation": [{"id": ident(2)}]}
        self.api.source_rows = list(self.api.pages.values())
        self.run_export()
        content = self.managed_path().read_text()
        self.assertIn("Second--" + ident(2) + ".md)", content)
        self.assertIn("[original in Notion](https://www.notion.so/" + ident(1).replace("-", ""), content)

    def test_unrelated_vault_file_untouched(self):
        target = self.vault / "My note.md"
        target.write_text("private local note")
        self.run_export()
        self.assertEqual(target.read_text(), "private local note")

    def test_unknown_file_collision_preserved(self):
        publisher = b.Publisher(self.config, self.state)
        publisher.initialize()
        target = publisher.root / "Start Here.md"
        target.write_text("My index")
        result = self.run_export()
        self.assertEqual(target.read_text(), "My index")
        self.assertEqual(result["result"], "attention-needed")

    def test_active_run_lock(self):
        with b.locked(self.state):
            with self.assertRaisesRegex(b.BridgeError, "already active"):
                self.run_export()

    def test_recursive_child_pages(self):
        self.api.pages[ident(20)] = page(20, title="Nested note")
        self.api.child_blocks[ident(1)] = [block(20, "child_page", {"title": "Nested note"}, True)]
        result = self.run_export()
        self.assertEqual(result["selected_records"], 2)
        self.assertIn("Nested note", self.managed_path(ident(20)).read_text())

    def test_mid_download_remote_edit_stops_publish(self):
        original = self.api.page
        def changed(i):
            result = original(i)
            result["last_edited_time"] = "2026-09-19T12:01:00Z"
            return result
        self.api.page = changed
        with self.assertRaisesRegex(b.BridgeError, "changed during"):
            self.run_export()
        self.assertFalse((self.vault / "Notion Reference").exists())

    def test_page_limit_fails_closed(self):
        self.config["max_pages"] = 0
        with self.assertRaises(b.BridgeError):
            self.run_export()

    def test_unsafe_group_fails_before_publish(self):
        self.config["data_sources"][0]["folder"] = "../../outside"
        with self.assertRaises(b.BridgeError):
            self.run_export()
        self.assertFalse((self.vault / "Notion Reference").exists())


class MacSetupTests(unittest.TestCase):
    def test_launch_agent_has_no_token_and_roundtrips(self):
        p = m.make_plist(Path("/usr/local/bin/python3"), Path("/tmp/example-bridge/NotionObsidianBridge"))
        data = plistlib.dumps(p)
        self.assertEqual(plistlib.loads(data)["StartInterval"], 3600)
        self.assertEqual(plistlib.loads(data)["ProgramArguments"][-1], "sync")
        self.assertNotIn(b"token", data)
        self.assertNotIn(b"KeepAlive", data)

    def test_schedule_interval_safety(self):
        with self.assertRaises(b.BridgeError):
            m.make_plist(Path("/python"), Path("/app"), 1)

    def test_config_has_no_credentials(self):
        data = b.read_json(Path(__file__).parent / "defaults.json")
        self.assertEqual(len(data["data_sources"]), 7)
        self.assertEqual(len(data["pages"]), 3)
        self.assertNotIn("token", json.dumps(data).lower())
        for source in data["data_sources"]:
            b.uid(source["id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
