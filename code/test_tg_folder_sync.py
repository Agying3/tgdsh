import json
import unittest

from gotd_collector import GroupSpec, TgCliProcess
from tg_folder_sync import (
    SharedFolderError, parse_shared_folder, read_shared_groups,
)


def folder_dump(*, include_peers=None, pinned_peers=None, folder_id=7, title="gr oups"):
    include_peers = include_peers or []
    pinned_peers = pinned_peers or []
    rows = [
        "messages.dialogFilters",
        "  filters:",
        "  - dialogFilterChatlist",
        f"    id: {folder_id}",
        "    title: textWithEntities",
        f"      text: \"{title}\"",
        "      entities:",
        "    pinned_peers:",
    ]
    for peer_type, identifier in pinned_peers:
        rows += [f"    - {peer_type}", f"      {identifier[0]}: {identifier[1]}"]
    rows.append("    include_peers:")
    for peer_type, identifier in include_peers:
        rows += [f"    - {peer_type}", f"      {identifier[0]}: {identifier[1]}"]
    return "\n".join(rows)


class FakeRunner:
    def __init__(self, dump, chats):
        self.dump = dump
        self.chats = chats
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if "--debug-invoker" in argv:
            output = self.dump
        elif "chats" in argv:
            output = json.dumps(self.chats, ensure_ascii=False)
        else:
            raise AssertionError(f"unexpected command: {argv!r}")

        class Result:
            stdout = output

        return Result()


def input_peer_channel(channel_id):
    return ("inputPeerChannel", ("channel_id", channel_id))


def input_peer_chat(chat_id):
    return ("inputPeerChat", ("chat_id", chat_id))


def input_peer_user(user_id):
    return ("inputPeerUser", ("user_id", user_id))


class SharedFolderSyncTests(unittest.TestCase):
    def test_parses_selected_shared_folder_title_and_typed_peers(self):
        raw = folder_dump(include_peers=[input_peer_channel(101), input_peer_chat(202), input_peer_user(303)])
        folder = parse_shared_folder(raw, 7)
        self.assertEqual(folder.title, "gr oups")
        self.assertEqual([peer.key for peer in folder.peers], [("channel", "101"), ("chat", "202")])

    def test_read_reconciles_additions_removals_and_keeps_old_alias(self):
        raw = folder_dump(include_peers=[input_peer_channel(101), input_peer_chat(202)])
        chats = [
            {"peer": {"type": "channel", "id": 101, "username": "one", "name": "One"}},
            {"peer": {"type": "chat", "id": 202, "name": "Two"}},
            {"peer": {"type": "channel", "id": 999, "username": "removed", "name": "Removed"}},
        ]
        runner = FakeRunner(raw, chats)
        process = TgCliProcess("C:\tools\tg.exe", runner=runner, prefix=["--config", "private.yaml"])
        groups = read_shared_groups(process, 7, [GroupSpec("@one", "Keep this label"), GroupSpec("@removed", "Removed")])
        self.assertEqual([(group.peer, group.name, group.enabled) for group in groups.values()], [
            ("@one", "Keep this label", True), ("id:202", "Two", True),
        ])
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[0][0], ["C:\tools\tg.exe", "--config", "private.yaml",
                                                "--debug-invoker", "--output", "json", "folders", "list"])
        self.assertEqual(runner.calls[1][0][-3:], ["chats", "list", "--limit", "10000"][-3:])
        self.assertTrue(all(call[1]["shell"] is False for call in runner.calls))

    def test_empty_folder_is_a_valid_complete_empty_snapshot(self):
        runner = FakeRunner(folder_dump(), [])
        groups = read_shared_groups(TgCliProcess(runner=runner), 7, [GroupSpec("@stale")])
        self.assertEqual(groups, {})

    def test_incomplete_member_response_cannot_replace_the_monitored_scope(self):
        raw = folder_dump().removesuffix("\n    include_peers:")
        with self.assertRaises(SharedFolderError):
            parse_shared_folder(raw, 7)

    def test_unknown_or_ambiguous_member_fails_whole_snapshot(self):
        raw = folder_dump(include_peers=[input_peer_channel(101)])
        with self.subTest("missing"):
            runner = FakeRunner(raw, [])
            with self.assertRaises(SharedFolderError):
                read_shared_groups(TgCliProcess(runner=runner), 7, [GroupSpec("@preserve-on-error")])
        with self.subTest("ambiguous"):
            chats = [
                {"peer": {"type": "channel", "id": 101, "username": "same"}},
                {"peer": {"type": "channel", "id": 101, "username": "same"}},
            ]
            with self.assertRaises(SharedFolderError):
                read_shared_groups(TgCliProcess(runner=FakeRunner(raw, chats)), 7, [])

    def test_selected_folder_id_is_required_and_duplicate_id_fails(self):
        raw = folder_dump(folder_id=8)
        with self.assertRaises(SharedFolderError):
            parse_shared_folder(raw, 7)
        duplicate = folder_dump(folder_id=7) + "\n  - dialogFilterChatlist\n    id: 7\n    title: textWithEntities\n      text: duplicate\n    pinned_peers:\n    include_peers:"
        with self.assertRaises(SharedFolderError):
            parse_shared_folder(duplicate, 7)

    def test_id_type_collision_fails_closed(self):
        raw = folder_dump(include_peers=[input_peer_chat(101), input_peer_channel(101)])
        chats = [
            {"peer": {"type": "chat", "id": 101, "name": "chat"}},
            {"peer": {"type": "channel", "id": 101, "name": "channel"}},
        ]
        with self.assertRaises(SharedFolderError):
            read_shared_groups(TgCliProcess(runner=FakeRunner(raw, chats)), 7, [])


if __name__ == "__main__":
    unittest.main()
