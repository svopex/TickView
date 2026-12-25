"""Testy údajů dialogu O aplikaci (tickview/ui/about_dialog.py)."""

import os
import unittest
from pathlib import Path

from tickview.ui.about_dialog import changelog_text, short_path


class AboutTest(unittest.TestCase):
    def test_short_path(self) -> None:
        # Domovská složka se zkrátí na ~, cesta mimo ni zůstane celá
        self.assertEqual(short_path(Path.home() / "TickView" / "data"), os.path.join("~", "TickView", "data"))
        outside = str(Path(Path.home().anchor) / "srv" / "tickview")
        self.assertEqual(short_path(outside), outside)

    def test_changelog_starts_with_version(self) -> None:
        # Úvod souboru je jen pro GitHub – dialog začíná první verzí v obou jazycích
        for language in ("cs", "en"):
            self.assertRegex(changelog_text(language), r"^## \d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
