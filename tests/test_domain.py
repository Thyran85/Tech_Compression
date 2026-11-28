import unittest

from compression_app.domain import detect_kind, parse_measurement_size


class MediaClassificationTests(unittest.TestCase):
    def test_detect_kind_is_case_insensitive(self):
        self.assertEqual(detect_kind("clip.MP4"), "vidéo")
        self.assertEqual(detect_kind("photo.JpG"), "image")
        self.assertEqual(detect_kind("recording.FLAC"), "audio")
        self.assertEqual(detect_kind("notes.unknown"), "texte")

    def test_parse_measurement_size_rejects_invalid_dimensions(self):
        self.assertEqual(parse_measurement_size("1280x720"), (1280, 720))
        for value in ("640", "640x0", "-1x360", "wide x tall"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_measurement_size(value)


if __name__ == "__main__":
    unittest.main()
