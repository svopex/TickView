"""Vlastní indikátory – každý ve vlastním adresáři <název>/ se souborem indicator.py.

Adresář indikátoru je zcela samostatný: kromě indicator.py může mít locales.py
se slovníkem EN (anglické překlady svých textů, indikátor ho předá v atributu
translations), README.md, testy v tests/, zdrojový kód originálu v source/
(Pine, MQL) a další soubory (data).
"""

from pathlib import Path

# Adresář vlastních indikátorů a balíček, pod kterým se jejich moduly importují
CUSTOM_DIR = Path(__file__).parent
CUSTOM_PACKAGE = __name__


def indicator_dirs(root: Path = CUSTOM_DIR) -> list[Path]:
    """Adresáře vlastních indikátorů (podadresáře s indicator.py) podle abecedy.

    Pomocné adresáře (__pycache__, skryté) se přeskočí.

    Parametry:
        root: adresář s indikátory (výchozí CUSTOM_DIR; testy podvrhují jiný).
    """
    if not root.is_dir():
        return []
    return [
        directory
        for directory in sorted(root.iterdir())
        if directory.is_dir()
        and not directory.name.startswith(("_", "."))
        and (directory / "indicator.py").exists()
    ]
