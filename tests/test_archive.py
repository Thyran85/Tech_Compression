import tempfile
import unittest
from pathlib import Path

from compression_app.infrastructure.archive import (
    ArchiveFormatError,
    FileBinaryArchive,
    pack_bin,
)


class BinaryArchiveTests(unittest.TestCase):
    def test_pack_and_unpack_restores_payload_and_sanitizes_source_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "payload.mkv"
            source.write_bytes(b"compressed-media")
            archive_path = root / "media.bin"
            restored_path = root / "original_restaure.mkv"
            messages = []
            archive = FileBinaryArchive()

            archive.pack(
                str(archive_path),
                {
                    "v": 1,
                    "orig_name": "../../outside/original.mov",
                    "kind": "video",
                    "codec": "H.265",
                    "payload_ext": ".mkv",
                },
                str(source),
            )
            result = archive.unpack(str(archive_path), messages.append, {})

            self.assertEqual(Path(result), restored_path)
            self.assertEqual(restored_path.read_bytes(), b"compressed-media")
            self.assertTrue(messages)

    def test_rejects_truncated_header(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / "truncated.bin"
            archive_path.write_bytes(b"CMB1\x00\x00")

            with self.assertRaises(ArchiveFormatError):
                FileBinaryArchive().unpack(str(archive_path), lambda _: None, {})

    def test_rejects_unknown_text_decompressor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            payload = root / "payload"
            payload.write_bytes(b"compressed-text")
            archive_path = root / "text.bin"
            pack_bin(
                str(archive_path),
                {
                    "orig_name": "notes.txt",
                    "kind": "texte",
                    "codec": "missing",
                    "payload_ext": ".xz",
                },
                str(payload),
            )

            with self.assertRaises(ArchiveFormatError):
                FileBinaryArchive().unpack(str(archive_path), lambda _: None, {})

    def test_text_restoration_uses_injected_decompressor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            payload = root / "payload"
            payload.write_bytes(b"encoded")
            archive_path = root / "text.bin"
            pack_bin(
                str(archive_path),
                {
                    "orig_name": "notes.txt",
                    "kind": "texte",
                    "codec": "fake",
                    "payload_ext": ".fake",
                },
                str(payload),
            )

            restored_path = FileBinaryArchive().unpack(
                str(archive_path),
                lambda _: None,
                {"fake": lambda data: data.upper()},
            )

            self.assertEqual(Path(restored_path).read_bytes(), b"ENCODED")


if __name__ == "__main__":
    unittest.main()
