import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "engine"))
import seller_central_raw as raw


class ManifestWrite(unittest.TestCase):
    def test_interrupted_dump_preserves_previous_manifest(self):
        def interrupt(data, stream, **kwargs):
            stream.write("{")
            raise OSError("disk full")

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, "manifest.json")
            previous = json.dumps({"account": "中文", "pages": []}, ensure_ascii=False)
            target.write_text(previous, encoding="utf-8")
            with patch.object(raw, "load_pages", return_value=[]), \
                    patch.object(raw, "load_account", return_value={"name": "中文", "loginId": "fixture"}), \
                    patch.object(raw.json, "dump", side_effect=interrupt), \
                    self.assertRaisesRegex(OSError, "disk full"):
                raw.main(["--account", "中文", "--out", folder])
            self.assertEqual(target.read_text(encoding="utf-8"), previous)
            self.assertEqual(list(Path(folder).iterdir()), [target])
