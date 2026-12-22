"""The shipped staff pictures (docs/assets/avatars/) cover the shipped team."""
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class AvatarTests(unittest.TestCase):
    def test_every_shipped_staff_member_has_a_picture(self):
        org = tomllib.loads((ROOT / "examples" / "aljal.toml").read_text(encoding="utf-8"))
        missing = [s["name"] for s in org["staff"]
                   if not (ROOT / "docs" / "assets" / "avatars" / f"{s['name'].lower()}.png").is_file()]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
