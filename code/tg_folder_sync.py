"""Read and reconcile one Telegram shared chat folder through gotd/cli.

gotd/cli v0.12.1's ordinary folder JSON omits DialogFilterChatlist. Its
read-only debug invoker prints the full dialog-filter object; this module parses
only that response, then joins typed peer IDs against a bounded chat snapshot.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import Any, Iterable

from gotd_collector import (
    GroupSpec,
    TgCliProcess,
    TgCliProtocolError,
    build_argv,
    parse_jsonl,
    peer_key,
    resolve_groups,
)

CHAT_LIST_LIMIT = 10_000
FOLDER_TYPES = frozenset({"dialogFilter", "dialogFilterDefault", "dialogFilterChatlist"})
USER_PEER_TYPES = frozenset({"inputPeerUser", "inputPeerUserFromMessage", "inputPeerSelf"})


class SharedFolderError(TgCliProtocolError):
    """A folder snapshot is incomplete, ambiguous, or unsupported."""


@dataclass(frozen=True)
class FolderPeer:
    kind: str
    identifier: str

    @property
    def key(self) -> tuple[str, str]:
        return self.kind, self.identifier


@dataclass(frozen=True)
class SharedFolder:
    identifier: int
    title: str
    peers: tuple[FolderPeer, ...]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _field(lines: list[str], start: int, end: int, indent: int, name: str) -> tuple[int, str] | None:
    wanted = name.casefold().replace("_", "")
    for index in range(start, end):
        line = lines[index]
        if _indent(line) != indent:
            continue
        match = re.fullmatch(r"\s*([^:]+):\s*(.*?)\s*", line)
        if match and match[1].casefold().replace("_", "") == wanted:
            return index, match[2]
    return None


def _direct_scalar(lines: list[str], start: int, end: int, indent: int, names: tuple[str, ...]) -> str | None:
    for name in names:
        result = _field(lines, start, end, indent, name)
        if result is None:
            continue
        value = result[1].strip().strip('"')
        if value and not value.startswith("textWithEntities"):
            return value
        # TL entity titles are rendered as a nested textWithEntities object.
        nested = _field(lines, result[0] + 1, end, indent + 2, "text")
        if nested is not None:
            return nested[1].strip().strip('"')
        return ""
    return None


def _integer(value: str | None, label: str) -> int:
    if value is None or not re.fullmatch(r"[0-9]+", value.strip()):
        raise SharedFolderError(f"shared folder has invalid {label}")
    parsed = int(value)
    if parsed <= 0:
        raise SharedFolderError(f"shared folder has invalid {label}")
    return parsed


def _parse_peer(lines: list[str], start: int, end: int, indent: int) -> FolderPeer | None:
    match = re.fullmatch(rf" {{{indent}}}-\s*(\w+)\s*", lines[start])
    if not match:
        raise SharedFolderError("shared folder peer vector has an unsupported entry")
    constructor = match[1]
    if constructor == "inputPeerChannel":
        fields, kind = ("channel_id", "channelId"), "channel"
    elif constructor == "inputPeerChat":
        fields, kind = ("chat_id", "chatId"), "chat"
    elif constructor in USER_PEER_TYPES:
        return None
    else:
        raise SharedFolderError(f"unsupported Telegram peer in shared folder: {constructor}")
    identifier = _integer(_direct_scalar(lines, start + 1, end, indent + 2, fields), f"{kind} ID")
    return FolderPeer(kind, str(identifier))


def _peer_vector(lines: list[str], start: int, end: int, indent: int, field_name: str) -> list[FolderPeer]:
    found = _field(lines, start, end, indent, field_name)
    if found is None:
        raise SharedFolderError(f"shared folder omitted {field_name}")
    index, inline = found
    if inline:
        raise SharedFolderError(f"shared folder {field_name} is not a structured vector")
    # tdp formats vector items with the same prefix as the vector field line.
    item_indent = indent
    result: list[FolderPeer] = []
    cursor = index + 1
    while cursor < end:
        line = lines[cursor]
        current_indent = _indent(line)
        if not line.strip():
            cursor += 1
            continue
        # A vector item is emitted at the field's indentation, while child
        # fields are two spaces deeper. Check the item marker before treating
        # an equal-indented line as the next field.
        if current_indent < item_indent:
            break
        if current_indent == item_indent and not line.lstrip().startswith("- "):
            break
        if current_indent != item_indent or not line.lstrip().startswith("- "):
            raise SharedFolderError(f"shared folder {field_name} vector has an invalid shape")
        block_end = cursor + 1
        while block_end < end:
            next_line = lines[block_end]
            if next_line.strip() and _indent(next_line) <= item_indent:
                break
            block_end += 1
        peer = _parse_peer(lines, cursor, block_end, item_indent)
        if peer is not None:
            result.append(peer)
        cursor = block_end
    return result


def parse_shared_folder(text: str, folder_id: int) -> SharedFolder:
    """Parse an explicitly selected shared-folder object from gotd debug output."""
    if isinstance(folder_id, bool) or not isinstance(folder_id, int) or folder_id <= 0:
        raise ValueError("folder_id must be a positive integer")
    if not isinstance(text, str) or not text.strip():
        raise SharedFolderError("Telegram returned an empty shared-folder response")

    lines = re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines()
    roots = [i for i, line in enumerate(lines)
             if re.search(r"\bmessages\.dialogFilters(?:#[^\s]+)?\s*$", line.strip())]
    if not roots:
        raise SharedFolderError("Telegram dialog-filter response was not found")
    root = roots[-1]
    root_indent = _indent(lines[root])
    filters_field = _field(lines, root + 1, len(lines), root_indent + 2, "filters")
    if filters_field is None:
        raise SharedFolderError("Telegram dialog filters were omitted")
    # tdp's filters vector items align with its filters field line.
    item_indent = root_indent + 2

    selected: list[SharedFolder] = []
    cursor = filters_field[0] + 1
    while cursor < len(lines):
        line = lines[cursor]
        if line.strip().startswith("{") or (line.strip() and _indent(line) < item_indent):
            break
        constructor = re.fullmatch(rf" {{{item_indent}}}-\s*(\w+)\s*", line)
        if not constructor or constructor[1] not in FOLDER_TYPES:
            cursor += 1
            continue
        block_end = cursor + 1
        while block_end < len(lines):
            next_line = lines[block_end]
            if next_line.strip().startswith("{") or (next_line.strip() and _indent(next_line) <= item_indent):
                break
            block_end += 1
        kind = constructor[1]
        if kind == "dialogFilterChatlist":
            direct_indent = item_indent + 2
            identifier = _integer(_direct_scalar(lines, cursor + 1, block_end, direct_indent, ("id",)), "folder ID")
            if identifier == folder_id:
                title = _direct_scalar(lines, cursor + 1, block_end, direct_indent, ("title",))
                if title is None:
                    raise SharedFolderError("selected shared folder omitted its title")
                # Pinned peers are part of the folder snapshot as well as includes.
                includes = _peer_vector(lines, cursor + 1, block_end, direct_indent, "include_peers")
                pinned = _peer_vector(lines, cursor + 1, block_end, direct_indent, "pinned_peers")
                unique: dict[tuple[str, str], FolderPeer] = {}
                for peer in (*includes, *pinned):
                    unique.setdefault(peer.key, peer)
                selected.append(SharedFolder(identifier, title, tuple(unique.values())))
        cursor = block_end

    if len(selected) != 1:
        if not selected:
            raise SharedFolderError(f"shared folder {folder_id} was not present")
        raise SharedFolderError(f"shared folder {folder_id} was ambiguous")
    return selected[0]


def _read_debug_folders(process: TgCliProcess) -> str:
    argv = [process.executable, *process.prefix, "--debug-invoker", "--output", "json", "folders", "list"]
    try:
        result = process.runner(argv, capture_output=True, encoding="utf-8", check=True,
                                shell=False, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise SharedFolderError("shared-folder lookup timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise SharedFolderError(f"shared-folder lookup failed ({exc.returncode})") from exc
    output = getattr(result, "stdout", None)
    if not isinstance(output, str):
        raise SharedFolderError("shared-folder lookup returned no response")
    return output


def _read_chats(process: TgCliProcess) -> list[dict[str, Any]]:
    argv = build_argv(process.executable, "chats", prefix=process.prefix) + ["--limit", str(CHAT_LIST_LIMIT)]
    try:
        result = process.runner(argv, capture_output=True, encoding="utf-8", check=True,
                                shell=False, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise SharedFolderError("chat identity lookup timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise SharedFolderError(f"chat identity lookup failed ({exc.returncode})") from exc
    try:
        chats = parse_jsonl(getattr(result, "stdout", ""))
    except TgCliProtocolError as exc:
        raise SharedFolderError("chat identity response was malformed") from exc
    if len(chats) >= CHAT_LIST_LIMIT:
        raise SharedFolderError("chat identity response reached its safety limit")
    for row in chats:
        peer = row.get("peer")
        if not isinstance(peer, dict) or not isinstance(peer.get("type"), str):
            raise SharedFolderError("chat list contains a peer without a verified type")
    return chats


def read_shared_groups(process: TgCliProcess, folder_id: int,
                       previous_groups: Iterable[GroupSpec]) -> dict[tuple[str, str], GroupSpec]:
    """Return a complete folder group snapshot; raise on any unresolved member.

    Existing configured keys and names survive when their typed Telegram ID is
    still present. New members use the verified username or a cached id peer.
    Callers should retain prior aliases for the next lookup, but stop collection on failure.
    """
    folder = parse_shared_folder(_read_debug_folders(process), folder_id)
    if not folder.peers:
        return {}
    chats = _read_chats(process)
    rows_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    types_by_id: dict[str, set[str]] = {}
    for row in chats:
        identity = row["peer"]
        types_by_id.setdefault(str(identity.get("id")), set()).add(identity["type"])
        key = peer_key(identity)
        if key is not None:
            rows_by_key.setdefault(key, []).append(row)
    previous_by_key = resolve_groups(list(previous_groups), chats)

    result: dict[tuple[str, str], GroupSpec] = {}
    keys: set[str] = set()
    numeric_types: dict[str, str] = {}
    for member in folder.peers:
        matches = rows_by_key.get(member.key, [])
        if len(matches) != 1:
            raise SharedFolderError("shared-folder peer was not uniquely found in verified chats")
        identity = matches[0]["peer"]
        collision = numeric_types.get(member.identifier)
        if collision is not None and collision != member.kind:
            raise SharedFolderError("numeric ID collides across Telegram peer types")
        numeric_types[member.identifier] = member.kind

        old = previous_by_key.get(member.key)
        if old is not None:
            peer, name = old.peer, old.name or str(identity.get("name") or "")
        else:
            username = identity.get("username")
            peer = "@" + username.strip().lstrip("@") if isinstance(username, str) and username.strip() else f"id:{member.identifier}"
            name = str(identity.get("name") or "")
        if peer.startswith("id:") and len(types_by_id.get(member.identifier, ())) != 1:
            raise SharedFolderError("numeric alias collides with another cached peer type")
        normalized = peer.casefold()
        if normalized in keys:
            raise SharedFolderError("shared-folder member aliases are ambiguous")
        keys.add(normalized)
        result[member.key] = GroupSpec(peer, name, True)
    return result
