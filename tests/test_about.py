"""Testy dialogu O aplikaci: údaje o aplikaci a počítači a historie změn."""

import os
import unittest
from pathlib import Path
from unittest import mock

from tickview import __version__
from tickview.services import system_info
from tickview.services.system_info import InfoRow
from tickview.ui.about_dialog import changelog_text, info_text


class AboutTest(unittest.TestCase):
    def test_short_path(self) -> None:
        # Domovská složka se zkrátí na ~, cesta mimo ni zůstane celá
        self.assertEqual(system_info.short_path(Path.home() / "TickView" / "data"), os.path.join("~", "TickView", "data"))
        outside = Path(Path.home().anchor) / "srv" / "tickview"
        self.assertEqual(system_info.short_path(outside), str(outside))

    def test_rows_are_filled(self) -> None:
        rows = system_info.app_rows() + system_info.computer_rows()
        self.assertTrue(all(row.label and row.value for row in rows))
        # Verze knihovny grafů se čte z přibaleného souboru
        self.assertTrue(any(row.value.startswith("Lightweight Charts 4.") for row in rows))

    def test_unavailable_commands_are_skipped(self) -> None:
        # Bez gitu a systémových příkazů řádky chybí, ale dialog se sestaví
        for system in ("Darwin", "Linux", "Windows"):
            with (
                mock.patch.object(system_info, "_output", return_value=b""),
                mock.patch.object(system_info.platform, "system", return_value=system),
            ):
                self.assertEqual(system_info._build_rows(), [])
                self.assertTrue(all(row.value for row in system_info.computer_rows()))

    def test_info_text(self) -> None:
        text = info_text([("App", [InfoRow("Python", "3.13", "arm64"), InfoRow("Memory", "32 GB")])])
        self.assertEqual(text, f"TickView {__version__}\n\nApp\nPython: 3.13 · arm64\nMemory: 32 GB")

    def test_changelog_starts_with_version(self) -> None:
        # Úvod souboru je jen pro GitHub – dialog začíná první verzí v obou jazycích
        for language in ("cs", "en"):
            self.assertRegex(changelog_text(language), r"^## \d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
