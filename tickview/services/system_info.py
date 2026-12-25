"""Údaje o aplikaci a počítači pro dialog O aplikaci a hlášení chyb.

Údaj, který na daném systému nejde zjistit, se vynechá. První volání spouští
systémové příkazy (git, sysctl, ioreg), proto patří mimo smyčku událostí; výsledky
příkazů se za běhu procesu nemění, takže další volání jdou z paměti.
"""

import os
import platform
import plistlib
import re
import subprocess
from datetime import datetime
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import NamedTuple

from tickview.config import DATA_DIR, PROJECT_ROOT
from tickview.i18n import N_, plural, tr

# Knihovna grafů přibalená v aplikaci; verze je v úvodním komentáři souboru
CHART_LIBRARY = PROJECT_ROOT / "tickview" / "ui" / "static" / "lightweight-charts.standalone.production.js"
# Nejdelší čekání na systémový příkaz (běžně trvá jednotky až desítky milisekund)
COMMAND_TIMEOUT_S = 3


class InfoRow(NamedTuple):
    """Řádek údajů: popisek, hodnota a doplněk (méně důležitý, může chybět); texty jsou přeložené."""

    label: str
    value: str
    detail: str = ""

    def text(self) -> str:
        """Řádek jako text ke zkopírování."""
        return f"{self.label}: {self.value}" + (f" · {self.detail}" if self.detail else "")


@cache
def _output(*command: str) -> bytes:
    """Výstup systémového příkazu spuštěného ve složce projektu; prázdný, když příkaz chybí nebo selže."""
    try:
        return subprocess.run(
            command, cwd=PROJECT_ROOT, capture_output=True, check=True, timeout=COMMAND_TIMEOUT_S
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return b""


def _sysctl(name: str) -> str:
    """Hodnota nastavení jádra macOS (např. "hw.model")."""
    return _output("sysctl", "-n", name).decode()


def _file_match(path: str | Path, pattern: str) -> str:
    """První skupina regulárního výrazu nalezená na začátku souboru ("" = soubor nebo text chybí).

    Parametry:
        path: textový soubor.
        pattern: regulární výraz s jednou skupinou.
    """
    try:
        with open(path, encoding="utf-8") as file:
            match = re.search(pattern, file.read(4096))
    except OSError:
        return ""
    return match.group(1).strip() if match else ""


@cache
def package_version(name: str) -> str:
    """Nainstalovaná verze balíčku, nebo pomlčka, když balíček chybí.

    Parametry:
        name: název distribuce v pip (např. "nicegui").
    """
    try:
        return version(name)
    except PackageNotFoundError:
        return "–"


def short_path(path: Path) -> str:
    """Cesta s domovskou složkou zkrácenou na ~ (jiná cesta zůstane celá).

    Parametry:
        path: absolutní cesta k souboru nebo složce.
    """
    try:
        return f"~{os.sep}{path.relative_to(Path.home())}"
    except (ValueError, RuntimeError):
        # Cesta mimo domovskou složku, nebo domovskou složku nejde zjistit
        return str(path)


def is_mac() -> bool:
    """True na macOS."""
    return platform.system() == "Darwin"


def _build_rows() -> list[InfoRow]:
    """Sestavení podle gitu (pořadí a zkratka commitu, datum); bez repozitáře (stažený zip) prázdné."""
    # Bez kontroly .git by git našel i cizí repozitář v nadřazené složce
    if not (PROJECT_ROOT / ".git").exists():
        return []
    commit = _output("git", "log", "-1", "--format=%h %ct").decode().split()
    if len(commit) != 2:
        return []
    created = datetime.fromtimestamp(int(commit[1])).strftime("%d.%m.%Y %H:%M")
    return [
        InfoRow(tr("Sestavení"), _output("git", "rev-list", "--count", "HEAD").decode(), commit[0]),
        InfoRow(tr("Vytvořeno"), created),
    ]


def app_rows() -> list[InfoRow]:
    """Údaje o aplikaci: sestavení, Python a hlavní knihovny."""
    charts = _file_match(CHART_LIBRARY, r"Lightweight Charts\S* v([\d.]+)")
    return [
        *_build_rows(),
        InfoRow("Python", platform.python_version(), platform.machine()),
        InfoRow(tr("Rozhraní"), f"NiceGUI {package_version('nicegui')}"),
        InfoRow(tr("Grafy"), f"Lightweight Charts {charts}".strip()),
        InfoRow(tr("Výpočty"), f"pandas {package_version('pandas')}", f"pandas-ta {package_version('pandas-ta')}"),
    ]


def _model() -> tuple[str, str]:
    """Model počítače jako (název, označení), např. („Mac Studio (2023)“, „Mac14,13“)."""
    if not is_mac():
        return _file_match("/sys/devices/virtual/dmi/id/product_name", r"(.+)"), ""
    model = _sysctl("hw.model")
    try:
        # Obchodní název (bajty zakončené nulou) mají jen počítače s Apple Silicon
        product = plistlib.loads(_output("ioreg", "-ar", "-d1", "-k", "product-name"))[0]["product-name"]
        name = product.decode().rstrip("\0")
    except (ValueError, LookupError, AttributeError):
        name = model
    return name, model if name != model else ""


def _system() -> tuple[str, str]:
    """Operační systém jako (název a verze, sestavení), např. („macOS 15.1“, „24B83“)."""
    if is_mac():
        return f"macOS {platform.mac_ver()[0]}", _sysctl("kern.osversion")
    if platform.system() == "Linux":
        # Název distribuce, např. „Ubuntu 24.04 LTS“; doplněk je verze jádra
        name = _file_match("/etc/os-release", r'(?m)^PRETTY_NAME="?([^"\n]+)')
        return name or "Linux", platform.release()
    return f"{platform.system()} {platform.release()}", platform.version()


def _processor() -> tuple[str, str]:
    """Procesor jako (název, počet jader); počet jen na macOS, jinde Python zná jen vlákna."""
    if is_mac():
        cores = int(_sysctl("hw.physicalcpu") or 0)
        count = plural(cores, N_("jádro"), N_("jádra"), N_("jader")) if cores else ""
        return _sysctl("machdep.cpu.brand_string"), count
    if platform.system() == "Linux":
        return _file_match("/proc/cpuinfo", r"model name\s*:\s*(.+)"), ""
    return platform.processor(), ""


def _memory() -> str:
    """Velikost operační paměti, např. „32 GB“ (na Windows ji standardní knihovna nezná)."""
    try:
        return f"{round(os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30)} GB"
    except (AttributeError, ValueError, OSError):
        return ""


def computer_rows() -> list[InfoRow]:
    """Údaje o počítači a složkách aplikace; co nejde zjistit, chybí."""
    rows = [
        InfoRow(tr("Model"), *_model()),
        InfoRow(tr("Systém"), *_system()),
        InfoRow(tr("Procesor"), *_processor()),
        InfoRow(tr("Paměť"), _memory()),
        InfoRow(tr("Spuštěno z"), short_path(PROJECT_ROOT)),
        InfoRow(tr("Složka dat"), short_path(DATA_DIR)),
    ]
    return [row for row in rows if row.value]
