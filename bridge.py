#!/usr/bin/env python3
"""Read-only Notion exporter. Python standard library only; no remote writes."""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import random
import re
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

try:
    import msvcrt
except ImportError:  # macOS/Linux
    msvcrt = None


class BridgeError(Exception):
    """A safe-to-display operational error; never include response bodies or tokens."""


def uid(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        raise BridgeError("Invalid Notion ID in configuration or response.") from None


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path, fallback=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        if fallback is not None:
            return copy.deepcopy(fallback)
        raise BridgeError("A required configuration/state file is missing.") from None
    except (ValueError, OSError):
        raise BridgeError("Cannot read configuration/state. Restore it before syncing.") from None


def atomic_bytes(path, data):
    path = Path(path)
    if path.is_symlink():
        raise BridgeError("Refusing to replace a symbolic link.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".bridge-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path, value):
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


@contextlib.contextmanager
def locked(state_dir):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_dir / "run.lock"
    if lock_path.is_symlink():
        raise BridgeError("Unsafe lock path.")
    with lock_path.open("a+b") as stream:
        try:
            if fcntl is not None:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:
                if stream.tell() == 0:
                    stream.write(b"0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                raise BridgeError("This operating system does not provide a supported file lock.")
        except (BlockingIOError, OSError):
            raise BridgeError("Another bridge run is already active.") from None
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def redact(text):
    """Best effort, not a guarantee. Secrets never belong in the source workspace."""
    text = str(text)
    text = re.sub(r"(?i)\b(?:ntn_|secret_|nvapi-|sk-|ghp_|github_pat_)[A-Za-z0-9_-]{12,}",
                  "[REDACTED TOKEN]", text)
    text = re.sub(r"(?im)^(.*?\b(?:password|passwd|pw|api[ _-]?key|access[ _-]?token|"
                  r"notion[ _-]?token|client[ _-]?secret)\s*[:=]\s*).+$",
                  r"\1[REDACTED]", text)
    return text


def plain(parts):
    return "".join(p.get("plain_text", p.get("text", {}).get("content", "")) for p in parts or [])


def escaped(text):
    return re.sub(r"([\\`*_[\]<>|])", r"\\\1", redact(text))


def safe_link(url):
    if not isinstance(url, str) or len(url) > 8000:
        return ""
    if urlparse(url).scheme not in {"https", "http", "mailto"}:
        return ""
    if redact(url) != url or re.search(r"(?i)[?&](?:token|key|secret|signature|x-amz-signature|sig)=", url):
        return ""
    return quote(url, safe=":/?#=&%@+;,~!$'")


def rich(parts):
    out = []
    for part in parts or []:
        text = part.get("plain_text", part.get("text", {}).get("content", ""))
        if part.get("type") == "equation":
            out.append("$" + redact(part.get("equation", {}).get("expression", "")) + "$")
            continue
        value = escaped(text)
        ann = part.get("annotations", {})
        if ann.get("code"):
            fence = "`" * (max([len(x) for x in re.findall(r"`+", text)] or [0]) + 1)
            value = fence + " " + redact(text) + " " + fence
        else:
            for flag, mark in [("bold", "**"), ("italic", "*"), ("strikethrough", "~~")]:
                if ann.get(flag):
                    value = mark + value + mark
        url = safe_link(part.get("href") or part.get("text", {}).get("link", {}).get("url", "")) if part.get("text", {}).get("link") else safe_link(part.get("href", ""))
        mention = part.get("mention", {})
        if mention.get("type") == "page":
            url = "https://www.notion.so/" + uid(mention["page"]["id"]).replace("-", "")
        out.append(f"[{value}]({url})" if url else value)
    return "".join(out)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise BridgeError("Unexpected API redirect; request stopped to protect credentials.")


class Notion:
    def __init__(self, token, version="2026-03-11", opener=None, sleep=time.sleep, clock=time.monotonic):
        if not token or any(c.isspace() for c in token):
            raise BridgeError("The Notion token is empty or contains whitespace.")
        self._token = token
        self.version = version
        self.opener = opener or build_opener(NoRedirects())
        self.sleep, self.clock, self.last = sleep, clock, -1e9

    def request(self, method, path, payload=None):
        # GETs plus one strictly read-only POST endpoint. No general write client.
        valid_get = re.fullmatch(r"/(?:data_sources/[0-9a-f-]{36}|pages/[0-9a-f-]{36}(?:/properties/[^/?]+)?|blocks/[0-9a-f-]{36}/children)(?:\?[^#]*)?", path)
        valid_post = re.fullmatch(r"/data_sources/[0-9a-f-]{36}/query", path)
        if not ((method == "GET" and valid_get) or (method == "POST" and valid_post)):
            raise BridgeError("Endpoint is outside this exporter's read-only allowlist.")
        data = json.dumps(payload).encode() if payload is not None else None
        for attempt in range(6):
            self.sleep(max(0, 0.38 - (self.clock() - self.last)))
            req = Request("https://api.notion.com/v1" + path, data=data, method=method,
                          headers={"Authorization": "Bearer " + self._token,
                                   "Notion-Version": self.version, "Content-Type": "application/json"})
            self.last = self.clock()
            try:
                with self.opener.open(req, timeout=40) as response:
                    raw = response.read(12_000_001)
                if len(raw) > 12_000_000:
                    raise BridgeError("Notion response exceeded the safety size limit.")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise BridgeError("Notion returned an unexpected response shape. Previous copies were preserved.")
                return result
            except HTTPError as exc:
                status = exc.code
                if status in {429, 529, 500, 502, 503, 504} and attempt < 5:
                    try:
                        retry = max(0, float(exc.headers.get("Retry-After", 0)))
                    except ValueError:
                        retry = 0
                    if retry > 60:
                        raise BridgeError("Notion asked for a long cooldown. Try again later; copies were preserved.") from None
                    self.sleep(max(retry, min(2 ** attempt, 30)) + random.random() / 10)
                    continue
                if status in {401, 403, 404}:
                    raise BridgeError(f"Notion HTTP {status}: check the new token and access to every configured original database/page. No download was published.") from None
                raise BridgeError(f"Notion HTTP {status}. No download was published.") from None
            except (URLError, TimeoutError, ConnectionError):
                if attempt < 5:
                    self.sleep(min(2 ** attempt, 30))
                    continue
                raise BridgeError("Network/TLS connection failed. Previous copies were preserved.") from None
            except (ValueError, UnicodeError):
                raise BridgeError("Notion returned invalid JSON. Previous copies were preserved.") from None
        raise BridgeError("Notion retry limit reached.")

    def paginate(self, method, path, payload=None):
        cursor, seen = None, set()
        for _ in range(1000):
            query = dict(payload or {}, page_size=100)
            if cursor:
                query["start_cursor"] = cursor
            result = self.request(method, path + ("?" + urlencode(query) if method == "GET" else ""),
                                  query if method == "POST" else None)
            if not isinstance(result.get("results"), list) or type(result.get("has_more")) is not bool:
                raise BridgeError("Notion pagination response is incomplete.")
            yield from result["results"]
            if not result.get("has_more"):
                return
            cursor = result.get("next_cursor")
            if not cursor or cursor in seen:
                raise BridgeError("Notion returned a missing/repeated pagination cursor.")
            seen.add(cursor)
        raise BridgeError("Pagination safety limit exceeded.")

    def page(self, page_id):
        return self.request("GET", "/pages/" + uid(page_id))

    def children(self, block_id):
        return list(self.paginate("GET", "/blocks/" + uid(block_id) + "/children"))

    def rows(self, source_id):
        return list(self.paginate("POST", "/data_sources/" + uid(source_id) + "/query"))

    def expand_properties(self, page):
        page = copy.deepcopy(page)
        for prop in page.get("properties", {}).values():
            kind = prop.get("type")
            values = prop.get(kind) or []
            needed = prop.get("has_more") or (kind in {"title", "rich_text", "people"} and len(values) >= 25)
            if kind in {"relation", "title", "rich_text", "people"} and needed:
                prop_id = quote(str(prop["id"]), safe="%")
                path = "/pages/" + uid(page["id"]) + "/properties/" + prop_id
                items = list(self.paginate("GET", path))
                if any(not isinstance(x, dict) or kind not in x for x in items):
                    raise BridgeError("Notion property pagination is incomplete; refusing a partial export.")
                prop[kind] = [x[kind] for x in items]
                prop["has_more"] = False
        return page


def included(page):
    if page.get("archived") or page.get("in_trash"):
        return False
    props = page.get("properties", {})
    if any(props.get(k, {}).get("checkbox") is True for k in ("Example", "Template", "Archived")):
        return False
    for key in ("Status", "Status Input"):
        prop = props.get(key, {})
        v = prop.get(prop.get("type"), {}) or {}
        if isinstance(v, dict) and v.get("name") == "Archived":
            return False
    return True


def title_of(page):
    for prop in page.get("properties", {}).values():
        if prop.get("type") == "title":
            return redact(plain(prop.get("title")) or "Untitled")
    return "Untitled"


class Renderer:
    def __init__(self, api, limit=100000):
        self.api, self.limit, self.count = api, limit, 0
        self.child_pages = []
        self.warnings = set()

    def blocks(self, blocks, source_url, depth=0, ancestors=None):
        ancestors = ancestors or set()
        if depth > 30:
            raise BridgeError("Block nesting limit reached; refusing a partial export.")
        chunks = []
        for block in blocks:
            self.count += 1
            if self.count > self.limit:
                raise BridgeError("Block safety limit reached; refusing a partial export.")
            if block.get("archived") or block.get("in_trash"):
                continue
            kind = block.get("type", "unsupported")
            data = block.get(kind, {})
            text = rich(data.get("rich_text", []))
            block_id = uid(block["id"])
            block_url = source_url + "#" + block_id.replace("-", "")
            children = ""
            child_blocks = []
            if block.get("has_children") and kind not in {"child_page", "child_database", "meeting_notes"}:
                target = data.get("synced_from", {}).get("block_id") if kind == "synced_block" and data.get("synced_from") else block_id
                target = uid(target)
                if target in ancestors:
                    raise BridgeError("Cyclic synced blocks; refusing a partial export.")
                child_blocks = self.api.children(target)
                if kind != "table":
                    children = self.blocks(child_blocks, source_url, depth + 1, ancestors | {target})
            if kind == "paragraph":
                value = text
            elif kind.startswith("heading_"):
                value = "#" * min(int(kind[-1]) + 1, 6) + " " + text
            elif kind in {"bulleted_list_item", "numbered_list_item", "to_do"}:
                prefix = {"bulleted_list_item": "- ", "numbered_list_item": "1. ", "to_do": "- [x] " if data.get("checked") else "- [ ] "}[kind]
                value = prefix + text
                if children:
                    value += "\n" + "\n".join("    " + line for line in children.splitlines())
                    children = ""
            elif kind in {"callout", "quote"}:
                content = ("[!note]\n" if kind == "callout" else "") + text + ("\n\n" + children if children else "")
                value = "\n".join("> " + line for line in content.splitlines())
                children = ""
            elif kind in {"toggle", "template", "tab"}:
                value = "**" + (text or escaped(data.get("title", "Details"))) + "**"
            elif kind == "code":
                code = redact(plain(data.get("rich_text", [])))
                fence = "`" * max(3, 1 + max([len(s) for s in re.findall(r"`+", code)] or [0]))
                lang = re.sub(r"[^a-zA-Z0-9_+-]", "", data.get("language", ""))
                value = fence + lang + "\n" + code + "\n" + fence
            elif kind == "equation":
                value = "$$\n" + redact(data.get("expression", "")) + "\n$$"
            elif kind == "divider":
                value = "---"
            elif kind == "child_page":
                self.child_pages.append(block_id)
                value = f"[{escaped(data.get('title', 'Child page'))}](https://www.notion.so/{block_id.replace('-', '')})"
            elif kind == "link_to_page":
                target = data.get("page_id") or data.get("database_id")
                value = f"[Related Notion page](https://www.notion.so/{uid(target).replace('-', '')})" if target else "[Related page unavailable]"
            elif kind in {"bookmark", "link_preview"}:
                url = safe_link(data.get("url", ""))
                value = f"[{rich(data.get('caption')) or 'External link'}]({url})" if url else "[Unsafe or credential-bearing link omitted]"
            elif kind in {"image", "video", "audio", "pdf", "file", "embed", "child_database", "meeting_notes", "unsupported"}:
                self.warnings.add(kind)
                value = f"> [{kind.replace('_', ' ').title()}: open in Notion]({block_url}) — not copied offline."
            elif kind == "table":
                rows = [row.get("table_row", {}).get("cells", []) for row in child_blocks]
                self.count += len(rows)
                if self.count > self.limit:
                    raise BridgeError("Block safety limit reached.")
                width = max([len(row) for row in rows] or [0])
                strings = ["| " + " | ".join(rich(row[i]).replace("\n", "<br>") if i < len(row) else "" for i in range(width)) + " |" for row in rows]
                if strings:
                    if not data.get("has_column_header"):
                        strings.insert(0, "| " + " | ".join("Column " + str(i + 1) for i in range(width)) + " |")
                    strings.insert(1, "| " + " | ".join("---" for _ in range(width)) + " |")
                value = "\n".join(strings)
            elif kind in {"column", "column_list", "synced_block"}:
                value = ""
            elif kind in {"breadcrumb", "table_of_contents"}:
                value = ""
            else:
                self.warnings.add(kind)
                value = f"> [Unsupported block: {escaped(kind)}]({block_url})"
            chunks.append(value + ("\n\n" + children if children else ""))
        return "\n\n".join(x for x in chunks if x).strip()


def property_text(prop):
    kind = prop.get("type")
    value = prop.get(kind)
    if value is None:
        return ""
    if kind in {"title", "rich_text"}:
        return rich(value)
    if kind in {"select", "status"}:
        return escaped(value.get("name", ""))
    if kind == "multi_select":
        return ", ".join(escaped(x.get("name", "")) for x in value)
    if kind == "checkbox":
        return "Yes" if value else "No"
    if kind == "date":
        return escaped(value.get("start", "")) + (" to " + escaped(value["end"]) if value.get("end") else "")
    if kind == "relation":
        return ", ".join(f"[Related record](https://www.notion.so/{uid(x['id']).replace('-', '')})" for x in value)
    if kind == "people":
        return ", ".join(escaped(x.get("name") or "Person (see Notion)") for x in value)
    if kind == "files":
        return ", ".join(escaped(x.get("name", "Attachment")) for x in value) + " (open original in Notion)"
    if kind in {"formula", "rollup"}:
        if value.get("type") in {"array", "incomplete", "unsupported"}:
            return "Complex computed value — see Notion"
        return property_text({"type": value.get("type"), value.get("type"): value.get(value.get("type"))})
    if kind == "url":
        return safe_link(value) or "[Link omitted]"
    if isinstance(value, (str, int, float, bool)):
        return escaped(str(value))
    return "See original in Notion"


def snapshot(page, body, scope, group):
    page_id = uid(page["id"])
    title = title_of(page)
    source = "https://www.notion.so/" + page_id.replace("-", "")
    front = {"notion_id": page_id, "title": title, "aliases": [title], "source": source,
             "scope": scope, "record_type": group, "notion_last_edited": page.get("last_edited_time", ""),
             "managed_by": "notion-obsidian-bridge", "read_only_copy": True}
    yaml = "---\n" + "\n".join(k + ": " + json.dumps(v, ensure_ascii=False) for k, v in front.items()) + "\n---\n"
    metadata = []
    for name, prop in page.get("properties", {}).items():
        if prop.get("type") == "title" or name in {"Example", "Template", "Legacy Area"}:
            continue
        value = property_text(prop)
        if value:
            if re.search(r"(?i)password|api.?key|access.?token|secret", name):
                value = "[REDACTED]"
            metadata.append(f"- **{escaped(name)}:** {value}")
    # Redact values before serialization, not the serialized YAML/Markdown syntax.
    return yaml + f"\n# {escaped(title)}\n\n> [!info] Reference copy\n> Edit the [original in Notion]({source}). This is a snapshot, not a live database.\n\n" + "\n".join(metadata) + "\n\n" + body + "\n"


def collect(api, config):
    """Finish every read/render before publishing any reference content."""
    queue, records = [], {}
    for source in config["data_sources"]:
        api.request("GET", "/data_sources/" + uid(source["id"]))
        rows = api.rows(source["id"])
        for page in rows:
            if not included(page):
                continue
            name = page.get("properties", {}).get("Scope", {}).get("select") or {}
            scope = {"Work": "Work", "Personal & Other": "Personal", "Personal": "Personal"}.get(name.get("name"), "Unsorted")
            queue.append((page, source["folder"], scope, True))
    for item in config.get("pages", []):
        queue.append((api.page(item["id"]), item["folder"], item["scope"], item.get("recursive", False)))
    renderer = Renderer(api, config.get("max_blocks", 100000))
    for page, folder, scope, recurse in queue:
        page_id = uid(page["id"])
        if page_id in records or not included(page):
            continue
        if len(records) >= config.get("max_pages", 2000):
            raise BridgeError("Page limit reached; no partial export published.")
        page = api.expand_properties(page)
        source_url = "https://www.notion.so/" + page_id.replace("-", "")
        renderer.child_pages = []
        body = renderer.blocks(api.children(page_id), source_url, ancestors={page_id})
        children = list(renderer.child_pages)
        # Parent metadata must still match after fetching its entire block tree.
        after = api.page(page_id)
        if after.get("last_edited_time") != page.get("last_edited_time") or not included(after):
            raise BridgeError("A Notion page changed during download. Run again; previous copies were preserved.")
        records[page_id] = {"title": title_of(page), "scope": scope, "group": folder,
                            "content": snapshot(page, body, scope, folder)}
        if recurse:
            for child in children:
                if child not in records:
                    queue.append((api.page(child), folder, scope, True))
    return records, sorted(renderer.warnings)


def checked_path(root, relative):
    relative = PurePosixPath(relative)
    if relative.is_absolute() or not relative.parts or any(x in {"..", "."} for x in relative.parts):
        raise BridgeError("Unsafe output path. Nothing was written.")
    result = Path(root)
    if result.is_symlink():
        raise BridgeError("Symlink output folders are not supported.")
    for part in relative.parts:
        result /= part
        if result.is_symlink():
            raise BridgeError("Symlink output paths are not supported.")
    if not result.resolve().is_relative_to(Path(root).resolve()):
        raise BridgeError("Output path would escape its folder.")
    return result


def validate_vault(value):
    path = Path(value).expanduser()
    if not value or not path.is_absolute() or not path.is_dir():
        raise BridgeError("Choose an existing Obsidian vault folder, not the iCloud or Obsidian parent folder.")
    if path.is_symlink() or not (path / ".obsidian").is_dir():
        raise BridgeError("Selected folder has no .obsidian settings folder. Open the vault in Obsidian first.")
    if path.resolve() in {Path.home().resolve(), Path("/"), Path.home().resolve() / "Library"}:
        raise BridgeError("Refusing a broad folder as a vault.")
    return path.resolve()


def slug(title):
    value = re.sub(r"[^A-Za-z0-9 -]", "", redact(title))
    return re.sub(r"[ -]+", "-", value).strip("-")[:55] or "Note"


class Publisher:
    def __init__(self, config, state_dir):
        self.config = config
        self.vault = validate_vault(config["vault_path"])
        self.state_dir = Path(state_dir)
        self.root = checked_path(self.vault, config["output_folder"])
        self.manifest_path = self.state_dir / "manifest.json"
        self.manifest = read_json(self.manifest_path, {"files": {}, "install_id": config["install_id"]})
        if not isinstance(self.manifest, dict) or not isinstance(self.manifest.get("files"), dict):
            raise BridgeError("Manifest is damaged. Restore the original state; do not delete it to force a refresh.")
        if self.manifest.get("install_id") != config["install_id"]:
            raise BridgeError("Installation and state identities differ; restore the matching configuration.")
        seen_paths = set()
        for key, entry in self.manifest["files"].items():
            if key not in {"_index", "_status"}:
                uid(key)
            if (not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", "")))):
                raise BridgeError("Manifest entry is damaged. Restore the original state before syncing.")
            checked_path(self.root, entry["path"])
            normalized = entry["path"].casefold()
            if not normalized.endswith(".md") or normalized in seen_paths:
                raise BridgeError("Manifest paths conflict or are not Markdown. Nothing was written.")
            seen_paths.add(normalized)
        self.marker = self.root / ".bridge-owner.json"
        self.root_was_present = self.root.exists()
        if self.root_was_present:
            self.check_owner()
        elif self.manifest["files"]:
            raise BridgeError("Reference folder is missing/offloaded. Restore/download it; it was not recreated.")
        self.conflicts = []
        self.changed = 0

    def check_owner(self):
        checked_path(self.vault, self.config["output_folder"])
        checked_path(self.root, ".bridge-owner.json")
        owner = read_json(self.marker)
        if not isinstance(owner, dict) or owner.get("install_id") != self.config["install_id"]:
            raise BridgeError("Output folder belongs to another installation. It will not be overwritten.")

    def initialize(self):
        checked_path(self.vault, self.config["output_folder"])
        if self.root.exists():
            self.check_owner()
            return
        if self.root_was_present or self.manifest["files"]:
            raise BridgeError("Reference folder disappeared during download. It was not recreated.")
        self.root.mkdir(mode=0o700)
        write_json(self.marker, {"install_id": self.config["install_id"], "purpose": "Notion read-only reference copies"})

    def put(self, key, relative, content):
        self.check_owner()
        path = checked_path(self.root, relative)
        data = content.encode("utf-8")
        entry = self.manifest["files"].get(key)
        old = path.read_bytes() if path.exists() else None
        if old == data:
            self.manifest["files"][key] = {"path": relative, "sha256": digest(data)}
            write_json(self.manifest_path, self.manifest)
            return
        if (entry and (old is None or digest(old) != entry["sha256"])) or (not entry and old is not None):
            pending = checked_path(self.state_dir, "Conflicts/" + re.sub(r"[^a-zA-Z0-9-]", "-", key) + ".md")
            atomic_bytes(pending, data)
            self.conflicts.append(relative)
            return
        if old is not None:
            backup = checked_path(self.state_dir, "Backups/" + digest(old) + ".md")
            if not backup.exists():
                atomic_bytes(backup, old)
        # Recheck immediately before replacing; iCloud itself cannot be locked globally.
        checked_path(self.root, relative)
        if (path.read_bytes() if path.exists() else None) != old:
            raise BridgeError("Local file changed during publish. Stopped without replacing that file.")
        atomic_bytes(path, data)
        self.manifest["files"][key] = {"path": relative, "sha256": digest(data)}
        write_json(self.manifest_path, self.manifest)
        self.changed += 1

    def publish(self, records, warnings):
        paths = {}
        for page_id, record in records.items():
            group = record["group"]
            if not re.fullmatch(r"[A-Za-z][A-Za-z -]{0,40}", group) or record["scope"] not in {"Work", "Personal", "System", "Unsorted"}:
                raise BridgeError("Unsafe group name in configuration.")
            paths[page_id] = self.manifest["files"].get(page_id, {}).get("path") or f"{record['scope']}/{group}/{slug(record['title'])}--{page_id}.md"
            checked_path(self.root, paths[page_id])
        self.initialize()
        def local_links(content):
            for page_id, path in paths.items():
                token = page_id.replace("-", "")
                content = re.sub(r"\]\(https://(?:www\.)?notion\.so/" + token + r"\)",
                                 lambda _: "](@@LOCAL:" + page_id + "@@)", content)
            return content
        for page_id, record in records.items():
            content = local_links(record["content"])
            for other, path in paths.items():
                relative = os.path.relpath(path, str(PurePosixPath(paths[page_id]).parent))
                # Keep the primary original link online; only convert related-record links.
                if other != page_id:
                    content = content.replace("@@LOCAL:" + other + "@@", quote(relative, safe="/"))
                else:
                    content = content.replace("@@LOCAL:" + other + "@@", "https://www.notion.so/" + other.replace("-", ""))
            self.put(page_id, paths[page_id], content)
        lines = ["# Notion Reference", "", "> [!info] One-way snapshots", "> Notion is authoritative. Edit originals there; keep your own Obsidian notes outside this folder.", "",
                 f"[Open Notion workspace]({self.config['notion_home']})", "", "## Where things go", "",
                 "| Information | Location |", "| --- | --- |", "| Work records | Work |",
                 "| Personal records | Personal |", "| Missing Scope | Unsorted — set Scope in Notion |", "",
                 "See `Sync Status.md` for the last completed refresh and any conflicts.", ""]
        for scope in ("Work", "Personal", "Unsorted", "System"):
            groups = sorted({r["group"] for r in records.values() if r["scope"] == scope})
            if not groups:
                continue
            lines += ["## " + scope, ""]
            for group in groups:
                lines += ["### " + group, ""]
                selected = sorted(((key, r) for key, r in records.items() if r["scope"] == scope and r["group"] == group), key=lambda item: item[1]["title"].casefold())
                lines += [f"- [{escaped(r['title'])}]({quote(paths[key], safe='/')})" for key, r in selected]
                lines += [""]
        absent = [key for key in self.manifest["files"] if key not in records and not key.startswith("_")]
        if absent:
            lines += ["## Retained older copies", "", "These were not in this run's selection. They may be archived, moved, or no longer accessible; their local copies were not deleted.", ""]
            lines += [f"- [Retained record {key}]({quote(self.manifest['files'][key]['path'], safe='/')})" for key in absent]
        self.put("_index", "Start Here.md", "\n".join(lines) + "\n")
        status = {"last_attempt": now(), "result": "attention-needed" if self.conflicts else "success",
                  "selected_records": len(records), "files_changed": self.changed,
                  "conflicts": list(self.conflicts), "retained_older_copies": len(absent), "offline_omissions": warnings}
        previous = read_json(self.state_dir / "status.json", {})
        status["last_success"] = now() if not self.conflicts else previous.get("last_success")
        report = "# Sync Status\n\n" + ("Some copies need your attention. Local changes were preserved." if self.conflicts else "Reference copies refreshed successfully.") + "\n\n"
        report += "| Check | Latest completed publication |\n| --- | --- |\n"
        for label, value in [("Completed at (UTC)", status["last_attempt"]),
                             ("Last fully successful refresh", status["last_success"] or "None yet"),
                             ("Selected records", len(records)), ("Content files updated", self.changed),
                             ("Local conflicts", len(self.conflicts)), ("Retained older copies", len(absent))]:
            report += f"| {label} | {escaped(str(value))} |\n"
        if self.conflicts:
            report += "\n## Preserved local changes\n\nPause automatic sync and compare these notes with the proposed versions in the Mac's Conflicts folder.\n\n"
            report += "\n".join(f"- [{escaped(path)}]({quote(path, safe='/')})" for path in self.conflicts) + "\n"
        if warnings:
            report += "\n## Online-only content\n\nBlock types left as source links: " + ", ".join(escaped(w.replace("_", " ")) for w in warnings) + ".\n"
        report += "\nRun Status.command on your Mac to check newer failed attempts. This note records the last completed publication, not proof of iCloud delivery.\n"
        report += "\nMedia, embedded databases/charts, and unsupported blocks remain links to Notion, not offline copies. This is not a complete disaster-recovery backup.\n"
        self.put("_status", "Sync Status.md", report)
        if self.conflicts:
            status["result"] = "attention-needed"
            status["conflicts"] = list(self.conflicts)
            status["last_success"] = previous.get("last_success")
        write_json(self.state_dir / "status.json", status)
        return status


def sync(config, state_dir, api, dry_run=False):
    with locked(state_dir):
        publisher = Publisher(config, state_dir)  # validate before remote work
        records, warnings = collect(api, config)
        if dry_run:
            return {"result": "dry-run", "selected_records": len(records), "offline_omissions": warnings}
        return publisher.publish(records, warnings)

def load_release_config(source_dir):
    """Require user-owned configuration, never silently use synthetic fixture IDs."""
    config_path = Path(source_dir) / "defaults.local.json"
    if not config_path.is_file():
        raise BridgeError("Copy defaults.json to defaults.local.json and configure your own sources before setup.")
    config = read_json(config_path)
    if not isinstance(config, dict):
        raise BridgeError("Invalid local configuration.")
    sources = config.get("data_sources", [])
    pages = config.get("pages", [])
    if not isinstance(sources, list) or not isinstance(pages, list) or not (sources or pages):
        raise BridgeError("Configure at least one source or page.")
    try:
        ids = [uuid.UUID(str(item["id"])) for item in sources + pages]
    except (KeyError, TypeError, ValueError, AttributeError):
        raise BridgeError("Invalid source or page ID in local configuration.") from None
    if any(i.int <= 1000 for i in ids):
        raise BridgeError("Replace all synthetic example IDs before setup.")
    home = config.get("notion_home", "")
    if not isinstance(home, str) or not home.startswith("https://www.notion.so/") or home == "https://www.notion.so/":
        raise BridgeError("Set notion_home to your own Notion page URL.")
    return config
