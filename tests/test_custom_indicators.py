"""Struktura vlastních indikátorů (spuštění: python -m unittest).

Každý vlastní indikátor je samostatný adresář tickview/indicators/custom/<id>/
(pravidla v CLAUDE.md a skillu new-custom-indikator); test je vynucuje pro
všechny indikátory, i ty vytvořené ručně nebo zkopírované odjinud.
"""

import ast
import sys
import unittest
from pathlib import Path

from tickview.indicators.custom import indicator_dirs
from tickview.indicators.registry import get_indicator, load_errors

ROOT = Path(__file__).resolve().parent.parent
# Nejvyšší počet řádků README (hlavního i README indikátoru)
README_MAX_LINES = 500
# Povolené podadresáře indikátoru (zdroj originálu, testy, cache Pythonu)
ALLOWED_SUBDIRS = {"source", "tests", "__pycache__"}
# Moduly třetích stran a TickView, které indikátor smí importovat (kromě standardní knihovny)
ALLOWED_IMPORTS = {"pandas", "numpy", "tickview.indicators.api"}


def line_count(path: Path) -> int:
    """Počet řádků textového souboru."""
    return len(path.read_text(encoding="utf-8").splitlines())


def forbidden_imports(path: Path) -> list[str]:
    """Importy modulu mimo standardní knihovnu a ALLOWED_IMPORTS.

    Relativní importy (vlastní moduly adresáře indikátoru) jsou povolené.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    # Standardní knihovna se pozná podle kořene názvu, ostatní moduly podle celého názvu
    return [
        name for name in names
        if name.split(".")[0] not in sys.stdlib_module_names
        and name not in ALLOWED_IMPORTS
        and name.split(".")[0] not in ALLOWED_IMPORTS
    ]


class CustomIndicatorsTest(unittest.TestCase):
    """Povinné soubory, limity README, importy a shoda id s adresářem."""

    def test_main_readme_limit(self) -> None:
        self.assertLessEqual(line_count(ROOT / "README.md"), README_MAX_LINES)

    def test_directory_layout(self) -> None:
        for directory in indicator_dirs():
            with self.subTest(indicator=directory.name):
                # README a překlady jsou povinné, README má limit délky
                readme = directory / "README.md"
                self.assertTrue(readme.exists(), "chybí README.md")
                self.assertLessEqual(line_count(readme), README_MAX_LINES)
                self.assertTrue((directory / "locales.py").exists(), "chybí locales.py")
                # Zdroj originálu jen v source/, žádné jiné podadresáře (pine/, MT/…);
                # skryté adresáře (nástroje, editory) se nepočítají
                subdirs = {path.name for path in directory.iterdir() if path.is_dir() and not path.name.startswith(".")}
                self.assertLessEqual(subdirs, ALLOWED_SUBDIRS)
                # Discovery vleze jen do balíčků: bez __init__.py by se testy potichu přeskočily
                self.assertTrue((directory / "__init__.py").exists(), "chybí __init__.py")
                if (directory / "tests").is_dir():
                    self.assertTrue((directory / "tests" / "__init__.py").exists(), "tests/ nemá __init__.py")

    def test_imports_only_api(self) -> None:
        # Samostatnost: indikátor (mimo testy) importuje z TickView jen api
        for directory in indicator_dirs():
            for path in directory.glob("*.py"):
                with self.subTest(file=f"{directory.name}/{path.name}"):
                    self.assertEqual(forbidden_imports(path), [])

    def test_id_matches_directory(self) -> None:
        # id se ukládá do nastavení grafů a skill i testy ho odvozují z názvu adresáře
        for directory in indicator_dirs():
            with self.subTest(indicator=directory.name):
                self.assertIsNotNone(get_indicator(directory.name), load_errors())


if __name__ == "__main__":
    unittest.main()
