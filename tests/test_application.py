import json
import struct
import tempfile
import unittest
from pathlib import Path

from compression_app.application.service import CompressionService
from compression_app.infrastructure.archive import FileBinaryArchive


def make_options(**overrides):
    options = {
        "mode": "texte",
        "adaptive": False,
        "tcodec": "xz",
        "icodec": "AVIF",
        "acodec": "Opus",
        "vcodec": "H.265",
        "ratio": 30.0,
        "psnr_min": 35.0,
        "ssim_min": 0.95,
        "meas": "640x360",
        "twopass": True,
        "vakbps": 64.0,
        "denoise": 0,
        "height": "source",
        "clip": 10,
        "sanity": False,
    }
    options.update(overrides)
    return options


class FakeEngine:
    def create_candidates(self, path, kind, options, temp_dir, ratio, log):
        accepted = Path(temp_dir) / "accepted.xz"
        oversized = Path(temp_dir) / "oversized.xz"
        accepted.write_bytes(b"accepted-payload")
        oversized.write_bytes(b"oversized-payload")
        return [
            {
                "label": "accepted",
                "codec": "xz",
                "file": str(accepted),
                "ext": ".xz",
                "size": accepted.stat().st_size,
                "ok": True,
                "lossless": True,
                "key": (-accepted.stat().st_size, 0.0),
                "info": "lossless",
                "ssim": None,
                "apsnr": None,
            },
            {
                "label": "oversized",
                "codec": "bzip2",
                "file": str(oversized),
                "ext": ".bz2",
                "size": oversized.stat().st_size,
                "ok": False,
                "lossless": True,
                "key": (1000.0, 0.0),
                "info": "oversized",
                "ssim": None,
                "apsnr": None,
            },
        ]

    def text_decompressors(self):
        return {}


class CompressionServiceTests(unittest.TestCase):
    def test_selects_best_candidate_that_meets_target_and_writes_archive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.txt"
            source.write_text("original data", encoding="utf-8")
            output = root / "result.bin"
            messages = []
            service = CompressionService(FakeEngine(), FileBinaryArchive())

            original_size, archive_size = service.process_file(
                str(source), make_options(), messages.append, str(output)
            )

            contents = output.read_bytes()
            header_size = struct.unpack(">I", contents[4:8])[0]
            header = json.loads(contents[8 : 8 + header_size].decode("utf-8"))
            payload = contents[8 + header_size :]
            self.assertEqual(original_size, source.stat().st_size)
            self.assertEqual(archive_size, output.stat().st_size)
            self.assertEqual(header["codec"], "xz")
            self.assertEqual(payload, b"accepted-payload")
            self.assertTrue(any("MEILLEUR : accepted" in message for message in messages))

    def test_rejects_invalid_ratio_before_running_engine(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.txt"
            source.write_text("data", encoding="utf-8")
            service = CompressionService(FakeEngine(), FileBinaryArchive())

            with self.assertRaises(ValueError):
                service.process_file(
                    str(source), make_options(ratio=0), lambda _: None
                )


if __name__ == "__main__":
    unittest.main()
