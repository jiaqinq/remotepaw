"""Temp-only directory transfer regression tests; no sockets, config, or GUI.

The legacy no-filter branch is simulated locally; it does not require an old
interpreter or weaken the safety policy being tested.
"""
import argparse
import base64
import contextlib
import io
import os
from pathlib import Path
import socket
import tarfile
import tempfile
import unittest
from unittest import mock

import remotepaw as portal


class OfflineTransferTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.guards = []
        for owner, name in (
            (portal, "load_config"),
            (portal, "save_config"),
            (portal.http.client, "HTTPConnection"),
            (portal.subprocess, "Popen"),
            (socket, "socket"),
            (socket, "getaddrinfo"),
        ):
            patcher = mock.patch.object(
                owner, name,
                side_effect=AssertionError("forbidden external operation: " + name),
            )
            self.guards.append(patcher.start())
            self.addCleanup(patcher.stop)
        temporary = tempfile.TemporaryDirectory(prefix="remotepaw-transfer-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.src = self.root / "source"
        self.src.mkdir()
        self.dest = self.root / "destination"

    def tearDown(self):
        try:
            for guard in self.guards:
                guard.assert_not_called()
        finally:
            super().tearDown()

    def make_archive(self, entries):
        """Entries are (name, type, bytes-or-link-target)."""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, kind, content in entries:
                member = tarfile.TarInfo(name)
                member.type = kind
                if kind == tarfile.REGTYPE:
                    member.size = len(content)
                    tf.addfile(member, io.BytesIO(content))
                else:
                    if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                        member.linkname = content
                    tf.addfile(member)
        return buf.getvalue()

    def member_names(self, raw):
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
            return {member.name.rstrip("/") for member in tf.getmembers()}

    def make_symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("symlink unavailable: " + str(exc))


class DirectoryPackingTests(OfflineTransferTestCase):
    def test_roundtrip_preserves_unicode_binary_and_nested_empty_directories(self):
        (self.src / "空目录" / "nested").mkdir(parents=True)
        (self.src / "sub").mkdir()
        payload = b"\x00\xff\r\n\x80"
        (self.src / "sub" / "二进制.bin").write_bytes(payload)
        (self.src / "empty.txt").write_bytes(b"")
        raw, count, skipped = portal._pack_directory(self.src, set())
        self.assertEqual(count, 2)
        self.assertEqual(skipped, set())
        self.assertEqual(portal._extract_directory(raw, str(self.dest)), 2)
        self.assertEqual((self.dest / "sub" / "二进制.bin").read_bytes(), payload)
        self.assertEqual((self.dest / "empty.txt").read_bytes(), b"")
        self.assertTrue((self.dest / "空目录" / "nested").is_dir())

    def test_completely_empty_source_creates_destination(self):
        raw, count, skipped = portal._pack_directory(self.src, set())
        self.assertEqual((count, skipped), (0, set()))
        self.assertEqual(portal._extract_directory(raw, str(self.dest)), 0)
        self.assertTrue(self.dest.is_dir())
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_basename_skips_apply_to_files_and_directories_at_every_depth(self):
        (self.src / "node_modules").mkdir()
        (self.src / "node_modules" / "ignored").write_bytes(b"ignored")
        (self.src / "keep").mkdir()
        (self.src / "keep" / "node_modules").mkdir()
        (self.src / "keep" / ".DS_Store").write_bytes(b"ignored")
        (self.src / ".DS_Store").write_bytes(b"ignored")
        (self.src / "keep" / "build").write_bytes(b"ignored")
        (self.src / "keep" / "ok").write_bytes(b"ok")
        raw, count, skipped = portal._pack_directory(
            self.src, {"node_modules", ".DS_Store", "build"})
        self.assertEqual(count, 1)
        self.assertEqual(skipped, {"node_modules", ".DS_Store", "build"})
        self.assertEqual(self.member_names(raw), {"keep", "keep/ok"})
        complete, count, skipped = portal._pack_directory(self.src, set())
        self.assertEqual(count, 5)
        self.assertEqual(skipped, set())
        self.assertIn("keep/node_modules", self.member_names(complete))
        self.assertIn(".DS_Store", self.member_names(complete))

    def test_walk_scandir_failure_is_not_silently_ignored(self):
        def broken_walk(path, *args, **kwargs):
            self.assertTrue(callable(kwargs.get("onerror")))
            kwargs["onerror"](PermissionError("unreadable-subdirectory"))
            return iter(())

        with mock.patch.object(portal.os, "walk", side_effect=broken_walk):
            with self.assertRaisesRegex(portal.PortalError, "unreadable-subdirectory"):
                portal._pack_directory(self.src, set())

    def test_add_failure_aborts_packing_with_original_error(self):
        (self.src / "unreadable.txt").write_bytes(b"exists")
        with mock.patch.object(tarfile.TarFile, "add",
                               side_effect=PermissionError("unreadable.txt")) as add:
            with self.assertRaisesRegex(portal.PortalError, "unreadable.txt"):
                portal._pack_directory(self.src, set())
        self.assertEqual(add.call_count, 1)

    def test_unsupported_gettarinfo_result_is_not_silently_omitted(self):
        # TarFile.gettarinfo returns None for e.g. UNIX-domain sockets, and
        # TarFile.add then returns without ever invoking the entry filter.
        # A plain temporary file plus a metadata mock needs no real socket.
        (self.src / "unsupported-entry").write_bytes(b"placeholder")
        with mock.patch.object(tarfile.TarFile, "gettarinfo", return_value=None) as metadata:
            with self.assertRaises(portal.PortalError):
                portal._pack_directory(self.src, set())
        metadata.assert_called_once()

    def test_file_symlink_is_rejected_not_dereferenced_or_omitted(self):
        target = self.root / "outside-file"
        target.write_bytes(b"outside")
        self.make_symlink(self.src / "link", target)
        with self.assertRaises(portal.PortalError):
            portal._pack_directory(self.src, set())

    def test_directory_symlink_is_rejected_not_silently_omitted(self):
        target = self.root / "outside-directory"
        target.mkdir()
        self.make_symlink(self.src / "link", target, directory=True)
        with self.assertRaises(portal.PortalError):
            portal._pack_directory(self.src, set())

    def test_hardlinked_files_are_explicitly_rejected(self):
        first = self.src / "a"
        first.write_bytes(b"hardlink")
        try:
            os.link(str(first), str(self.src / "b"))
        except (OSError, NotImplementedError) as exc:
            self.skipTest("hardlink unavailable: " + str(exc))
        with self.assertRaises(portal.PortalError):
            portal._pack_directory(self.src, set())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable on this OS")
    def test_source_fifo_is_explicitly_rejected(self):
        os.mkfifo(str(self.src / "pipe"))
        with self.assertRaises(portal.PortalError):
            portal._pack_directory(self.src, set())


class DirectoryExtractionTests(OfflineTransferTestCase):
    def test_all_paths_are_prevalidated_before_first_member_is_written(self):
        dangerous_names = (
            "../escaped", "safe/../../escaped", "/absolute", "\\absolute",
            "..\\escaped", "safe\\..\\..\\escaped", "C:/escaped",
            "C:relative", "safe/name:stream", "//server/share/file",
            "\\\\server\\share\\file",
        )
        for dangerous in dangerous_names:
            with self.subTest(name=dangerous):
                raw = self.make_archive([
                    ("would-be-written", tarfile.REGTYPE, b"first"),
                    (dangerous, tarfile.REGTYPE, b"bad"),
                ])
                # Never let a regression attempt absolute/UNC writes or create
                # device nodes: invalid archives must not reach extractall.
                with mock.patch.object(tarfile.TarFile, "extractall",
                                       side_effect=AssertionError("unsafe extraction")) as extract:
                    with self.assertRaises(portal.PortalError):
                        portal._extract_directory(raw, str(self.dest))
                extract.assert_not_called()
                self.assertFalse((self.dest / "would-be-written").exists())
                self.assertFalse((self.root / "escaped").exists())

    def test_links_and_special_entries_are_prevalidated_before_writing(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE,
                     tarfile.CHRTYPE, tarfile.BLKTYPE):
            with self.subTest(kind=kind):
                raw = self.make_archive([
                    ("would-be-written", tarfile.REGTYPE, b"first"),
                    ("unsupported", kind, "../outside"),
                ])
                # Never let a regression attempt absolute/UNC writes or create
                # device nodes: invalid archives must not reach extractall.
                with mock.patch.object(tarfile.TarFile, "extractall",
                                       side_effect=AssertionError("unsafe extraction")) as extract:
                    with self.assertRaises(portal.PortalError):
                        portal._extract_directory(raw, str(self.dest))
                extract.assert_not_called()
                self.assertFalse((self.dest / "would-be-written").exists())

    def test_archive_symlink_pivot_does_not_write_outside(self):
        outside = self.root / "outside"
        outside.mkdir()
        raw = self.make_archive([
            ("pivot", tarfile.SYMTYPE, str(outside)),
            ("pivot/escaped", tarfile.REGTYPE, b"bad"),
        ])
        with self.assertRaises(portal.PortalError):
            portal._extract_directory(raw, str(self.dest))
        self.assertEqual(list(outside.iterdir()), [])

    def test_existing_destination_symlink_escape_is_rejected(self):
        self.dest.mkdir()
        outside = self.root / "destination-sibling"
        outside.mkdir()
        sentinel = outside / "sentinel"
        sentinel.write_bytes(b"unchanged")
        self.make_symlink(self.dest / "pivot", outside, directory=True)
        raw = self.make_archive([
            ("would-be-written", tarfile.REGTYPE, b"first"),
            ("pivot/sentinel", tarfile.REGTYPE, b"changed"),
        ])
        with self.assertRaises(portal.PortalError):
            portal._extract_directory(raw, str(self.dest))
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        self.assertFalse((self.dest / "would-be-written").exists())

    @unittest.skipIf(os.name == "nt", "backslash is a separator on Windows")
    def test_posix_literal_backslash_symlink_escape_is_rejected_without_filter(self):
        self.dest.mkdir()
        sentinel = self.root / "outside-sentinel"
        sentinel.write_bytes(b"unchanged")
        # POSIX retains this backslash in a single filename; checking only
        # the normalized 'pivot/file' would inspect a different path.
        member_name = r"pivot\file"
        self.make_symlink(self.dest / member_name, sentinel)
        raw = self.make_archive([
            ("would-be-written", tarfile.REGTYPE, b"first"),
            (member_name, tarfile.REGTYPE, b"changed"),
        ])
        with mock.patch.dict(tarfile.__dict__):
            tarfile.__dict__.pop("data_filter", None)
            with mock.patch.object(portal.os, "makedirs") as mkdirs, \
                    mock.patch.object(tarfile.TarFile, "extractall",
                                      side_effect=AssertionError("unsafe extraction")) as extract:
                with self.assertRaises(portal.PortalError):
                    portal._extract_directory(raw, str(self.dest))
            mkdirs.assert_not_called()
            extract.assert_not_called()
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        self.assertFalse((self.dest / "would-be-written").exists())

    def test_resolved_sibling_with_same_string_prefix_is_rejected(self):
        self.dest.mkdir()
        outside = self.root / "destination-sibling"
        outside.mkdir()
        sentinel = outside / "sentinel"
        sentinel.write_bytes(b"unchanged")
        candidate = os.path.normcase(os.path.abspath(str(self.dest / "pivot" / "sentinel")))

        def resolved(path):
            absolute = os.path.abspath(path)
            if os.path.normcase(absolute) == candidate:
                return str(sentinel)
            return absolute

        raw = self.make_archive([("pivot/sentinel", tarfile.REGTYPE, b"bad")])
        with mock.patch.object(portal.os.path, "realpath", side_effect=resolved), \
                mock.patch.object(tarfile.TarFile, "extractall",
                                  side_effect=AssertionError("unsafe extraction")) as extract:
            with self.assertRaises(portal.PortalError):
                portal._extract_directory(raw, str(self.dest))
        extract.assert_not_called()
        self.assertEqual(sentinel.read_bytes(), b"unchanged")

    def test_invalid_or_truncated_archive_is_a_portal_error(self):
        raw = self.make_archive([("ok", tarfile.REGTYPE, b"payload")])
        # Include malformed DEFLATE, not just missing/truncated gzip headers.
        corrupt_deflate = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff\x07" + b"\x00" * 16
        for broken in (b"", b"not a tar or gzip", raw[:15], corrupt_deflate):
            with self.subTest(length=len(broken)):
                with self.assertRaises(portal.PortalError):
                    portal._extract_directory(broken, str(self.dest))

    def test_gzip_integrity_is_validated_before_any_destination_side_effects(self):
        # Stored DEFLATE blocks let us alter payload bytes without invalidating
        # DEFLATE itself. Only the gzip CRC/trailer detects this corruption.
        payload = b"unique-byte-exact-payload\x00\xff\r\n"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=0) as tf:
            member = tarfile.TarInfo("payload.bin")
            member.size = len(payload)
            tf.addfile(member, io.BytesIO(payload))
        raw = buf.getvalue()
        self.assertEqual(raw.count(payload), 1)
        wrong_crc = raw[:-8] + bytes([raw[-8] ^ 1]) + raw[-7:]
        corrupt_payload = raw.replace(payload, b"X" * len(payload), 1)

        for label, broken in (("wrong-crc", wrong_crc),
                              ("missing-eight-byte-trailer", raw[:-8]),
                              ("valid-deflate-corrupt-payload", corrupt_payload)):
            with self.subTest(corruption=label):
                with contextlib.ExitStack() as stack:
                    guards = [stack.enter_context(mock.patch.object(owner, name))
                              for owner, name in (
                                  (portal.os, "makedirs"),
                                  (portal.os, "mkdir"),
                                  (tarfile.TarFile, "extractall"),
                                  (io, "open"),
                              )]
                    guards.append(stack.enter_context(mock.patch("builtins.open")))
                    with self.assertRaises(portal.PortalError):
                        portal._extract_directory(broken, str(self.dest))
                    for guard in guards:
                        guard.assert_not_called()
                self.assertFalse(self.dest.exists())

        # Draining gzip for validation must still allow subsequent extraction
        # (which seeks backwards) of an intact archive and exact file bytes.
        self.assertEqual(portal._extract_directory(raw, str(self.dest)), 1)
        self.assertEqual((self.dest / "payload.bin").read_bytes(), payload)

    def test_extraction_filesystem_error_is_a_portal_error(self):
        raw = self.make_archive([("ok", tarfile.REGTYPE, b"payload")])
        with mock.patch.object(tarfile.TarFile, "extractall",
                               side_effect=PermissionError("destination-denied")):
            with self.assertRaisesRegex(portal.PortalError, "destination-denied"):
                portal._extract_directory(raw, str(self.dest))

    def test_extraction_type_error_never_retries_without_filter(self):
        raw = self.make_archive([("ok", tarfile.REGTYPE, b"payload")])
        with mock.patch.object(tarfile.TarFile, "extractall",
                               side_effect=TypeError("filter-execution-failed")) as extract:
            with self.assertRaisesRegex(portal.PortalError, "filter-execution-failed"):
                portal._extract_directory(raw, str(self.dest))
        extract.assert_called_once()
        self.assertFalse((self.dest / "ok").exists())

    def test_no_filter_compatibility_branch_still_rejects_unsafe_archives(self):
        original_extract = tarfile.TarFile.extractall
        supports_filter = hasattr(tarfile, "data_filter")
        calls = []

        def legacy_extract(tf, path=".", members=None, **kwargs):
            self.assertNotIn("filter", kwargs)
            calls.append(True)
            if supports_filter:
                return original_extract(tf, path, members=members, filter="fully_trusted")
            return original_extract(tf, path, members=members)

        with mock.patch.dict(tarfile.__dict__):
            tarfile.__dict__.pop("data_filter", None)
            with mock.patch.object(tarfile.TarFile, "extractall", new=legacy_extract):
                valid = self.make_archive([("ok", tarfile.REGTYPE, b"ok")])
                self.assertEqual(portal._extract_directory(valid, str(self.dest)), 1)
                self.assertEqual((self.dest / "ok").read_bytes(), b"ok")
                dangerous = self.make_archive([
                    ("never-written", tarfile.REGTYPE, b"no"),
                    ("link", tarfile.SYMTYPE, "../outside"),
                ])
                with self.assertRaises(portal.PortalError):
                    portal._extract_directory(dangerous, str(self.dest))
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.dest / "never-written").exists())


class TransferEntryPointTests(OfflineTransferTestCase):
    target = {"name": "offline", "cwd": None}

    def test_api_routes_use_the_shared_helpers(self):
        with mock.patch.object(portal, "_pack_directory",
                               return_value=(b"packed", 3, {"build"})) as pack:
            response = portal.api_untar(None, {"path": str(self.src), "skip": ["build"]})
        pack.assert_called_once()
        self.assertEqual(Path(pack.call_args[0][0]), self.src)
        self.assertEqual(set(pack.call_args[0][1]), {"build"})
        self.assertEqual(response["files"], 3)
        self.assertEqual(base64.b64decode(response["data"]), b"packed")
        with mock.patch.object(portal, "_extract_directory", return_value=3) as extract:
            response = portal.api_tar(None, {
                "dest": str(self.dest), "data": base64.b64encode(b"packed").decode("ascii"),
            })
        extract.assert_called_once_with(b"packed", str(self.dest))
        self.assertEqual(response["files"], 3)

    def test_cli_and_mcp_push_do_not_upload_after_packing_failure(self):
        args = argparse.Namespace(local=str(self.src), dest="remote", all=False)
        with mock.patch.object(portal, "get_target", return_value=self.target), \
                mock.patch.object(portal, "rpc") as rpc, \
                mock.patch.object(portal, "_pack_directory",
                                  side_effect=portal.PortalError("pack-failed")):
            with self.assertRaisesRegex(portal.PortalError, "pack-failed"):
                portal.cmd_push(args)
            response = portal.mcp_call(self.target, {
                "name": "remotepaw_push",
                "arguments": {"local": str(self.src), "dest": "remote"},
            })
        rpc.assert_not_called()
        self.assertTrue(response["isError"])
        self.assertIn("pack-failed", response["content"][0]["text"])

    def test_cli_and_mcp_push_share_default_skips_and_cli_all_disables_them(self):
        with mock.patch.object(portal, "get_target", return_value=self.target), \
                mock.patch.object(portal, "rpc", return_value={
                    "ok": True, "dest": "remote", "files": 2}) as rpc, \
                mock.patch.object(portal, "_pack_directory",
                                  return_value=(b"packed", 2, set())) as pack, \
                contextlib.redirect_stdout(io.StringIO()):
            for include_all in (False, True):
                args = argparse.Namespace(local=str(self.src), dest="remote", all=include_all)
                self.assertEqual(portal.cmd_push(args), 0)
            response = portal.mcp_call(self.target, {
                "name": "remotepaw_push",
                "arguments": {"local": str(self.src), "dest": "remote"},
            })
        self.assertFalse(response.get("isError"))
        self.assertEqual(pack.call_count, 3)
        self.assertEqual([set(call[0][1]) for call in pack.call_args_list],
                         [portal.DEFAULT_SKIP, set(), portal.DEFAULT_SKIP])
        self.assertEqual(rpc.call_count, 3)
        for call in rpc.call_args_list:
            self.assertEqual(call[0][1], "/tar")
            self.assertEqual(base64.b64decode(call[0][2]["data"]), b"packed")

    def test_cli_and_mcp_directory_pull_use_shared_extraction(self):
        def fake_rpc(target, path, payload, **kwargs):
            self.assertEqual(target, self.target)
            if path == "/stat":
                return {"ok": True, "exists": True, "dir": True}
            self.assertEqual(path, "/untar")
            self.assertEqual(set(payload["skip"]), portal.DEFAULT_SKIP)
            return {"ok": True, "path": "remote", "files": 7,
                    "data": base64.b64encode(b"packed").decode("ascii")}

        args = argparse.Namespace(remote="remote", local=str(self.dest), all=False)
        with mock.patch.object(portal, "get_target", return_value=self.target), \
                mock.patch.object(portal, "rpc", side_effect=fake_rpc), \
                mock.patch.object(portal, "_extract_directory", return_value=7) as extract, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(portal.cmd_pull(args), 0)
            response = portal.mcp_call(self.target, {
                "name": "remotepaw_pull",
                "arguments": {"remote": "remote", "local": str(self.dest)},
            })
        self.assertFalse(response.get("isError"))
        self.assertEqual(extract.call_count, 2)
        for call in extract.call_args_list:
            self.assertEqual(call[0][0], b"packed")
            self.assertEqual(Path(call[0][1]), self.dest)


if __name__ == "__main__":
    unittest.main()
