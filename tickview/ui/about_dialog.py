"""Dialog O aplikaci: produkt a verze, dlaždice (seznam změn podle verzí z CHANGELOG.md,
web projektu, zdrojový kód, hlášení chyb), sbalené technické údaje a patička s autorem."""

import base64
import os
import platform
import sys
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Callable

from nicegui import ui

from tickview import __version__
from tickview.config import DATA_DIR, PROJECT_ROOT
from tickview.i18n import N_, get_language, tr
from tickview.ui.templates import settings_header

# Web projektu (GitHub Pages), zdrojový kód a hlášení chyb
WEB_URL = "https://svopex.github.io/TickView/"
GITHUB_URL = "https://github.com/svopex/TickView"
ISSUES_URL = f"{GITHUB_URL}/issues"
LICENSE_URL = f"{GITHUB_URL}/blob/main/LICENSE"

# Web autora a kontaktní e-mail; e-mail je ve zdrojovém kódu obrácený a v base64,
# aby ho v repozitáři na GitHubu nenašli roboti; stejný řetězec je v data-email
# tlačítka Poslat e-mail v index.html (při změně upravit obojí)
AUTHOR_URL = "https://svopex.eu"
CONTACT_EMAIL = base64.b64decode("dWUueGVwb3ZzQHdlaXZrY2l0").decode()[::-1]

# Seznam změn podle verzí v kořeni projektu: česky CHANGELOG.md, ostatní jazyky
# CHANGELOG.<jazyk>.md (chybí-li, zobrazí se česká verze)
CHANGELOG_FILE = PROJECT_ROOT / "CHANGELOG.md"


def package_version(name: str) -> str:
    """Vrátí nainstalovanou verzi balíčku, nebo pomlčku, když balíček chybí.

    Parametry:
        name: název distribuce v pip (např. "nicegui").
    """
    try:
        return version(name)
    except PackageNotFoundError:
        return "–"


def short_path(path: str | Path) -> str:
    """Vrátí cestu s domovskou složkou zkrácenou na ~ (jiná cesta zůstane celá).

    Parametry:
        path: absolutní cesta k souboru nebo složce.
    """
    try:
        return f"~{os.sep}{Path(path).relative_to(Path.home())}"
    except (ValueError, RuntimeError):
        # Cesta mimo domovskou složku, nebo domovskou složku nejde zjistit
        return str(path)


def system_name() -> str:
    """Vrátí název a verzi operačního systému, např. „macOS 15.1“ nebo „Windows 11“."""
    if platform.system() == "Linux":
        # platform.platform() by přidal i architekturu a verzi glibc
        return f"Linux {platform.release()}"
    return platform.platform(terse=True).replace("-", " ", 1)


# Údaje se za běhu procesu nemění – zjistí se jen jednou, ne při každém
# sestavení stránky (dotazy na metadata balíčků čtou disk)
@cache
def system_rows() -> list[tuple[str, str]]:
    """Vrátí dvojice (popisek, hodnota) s údaji o systému a prostředí aplikace.

    Popisky jsou označené N_ (funkce je cachovaná); přeloží je až dialog.
    """
    return [
        (N_("Systém"), f"{system_name()} ({platform.machine() or '–'})"),
        ("Python", platform.python_version()),
        ("NiceGUI", package_version("nicegui")),
        ("pandas", package_version("pandas")),
        ("pandas-ta", package_version("pandas-ta")),
        (N_("Interpret"), short_path(sys.executable)),
        (N_("Složka dat"), short_path(DATA_DIR)),
    ]


def changelog_text(language: str) -> str:
    """Vrátí seznam změn v Markdownu od první verze (bez nadpisu a úvodu souboru).

    Parametry:
        language: kód jazyka rozhraní ("cs", "en"); vybírá soubor s překladem.
    """
    translated = CHANGELOG_FILE.with_name(f"CHANGELOG.{language}.md")
    path = translated if translated.exists() else CHANGELOG_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return tr("Seznam změn se nepodařilo načíst.")
    # Nadpis souboru a úvodní věta jsou jen pro GitHub; dialog má vlastní titulek,
    # proto se zobrazí až od první sekce verze („## 0.1.0 …“)
    _, sep, versions = text.partition("\n## ")
    return f"## {versions}" if sep else text


def build_changelog_dialog() -> ui.dialog:
    """Vytvoří (zavřený) dialog se seznamem změn podle verzí; otevírá se z dialogu O aplikaci."""
    with ui.dialog() as dialog, ui.card().classes("tv-settings changelog-dialog"):
        settings_header(dialog, tr("Seznam změn"))
        with ui.column().classes("changelog-content w-full"):
            ui.markdown(changelog_text(get_language())).classes("tv-markdown")
        with ui.row().classes("tv-settings-actions w-full"):
            ui.space()
            ui.button(tr("Zavřít"), color=None, on_click=dialog.close).props("flat no-caps").classes("tv-btn-cancel")
    return dialog


def tile_content(icon: str, title: str, note: str) -> None:
    """Vykreslí obsah dlaždice: ikona, název a vysvětlení pod ním (už přeložené texty)."""
    ui.icon(icon).classes("about-tile-icon")
    with ui.element("div").classes("about-tile-text"):
        ui.label(title).classes("about-tile-title")
        ui.label(note).classes("about-note")


def about_tile(icon: str, title: str, note: str, url: str = "", on_click: Callable[[], None] | None = None) -> None:
    """Vykreslí klikací dlaždici dialogu (volá se v kontextu stránky).

    Parametry:
        icon, title, note: obsah dlaždice (viz tile_content).
        url: stránka, kterou dlaždice otevře v nové záložce.
        on_click: akce dlaždice bez url.
    """
    # Odkaz nebo tlačítko (ne div) – dlaždice pak funguje i z klávesnice
    if url:
        tile = ui.element("a").props(f'href="{url}" target="_blank" rel="noopener"')
    else:
        tile = ui.element("button").props("type=button").on("click", on_click)
    with tile.classes("about-tile"):
        tile_content(icon, title, note)


def build_about_dialog() -> ui.dialog:
    """Vytvoří (zavřený) dialog O aplikaci v aktuálním kontextu stránky.

    Vrací dialog; otevírá se klikem na název aplikace a ikonou (i) dole v pravé svislé liště.
    """
    # Seznam změn je samostatný dialog vedle (ne uvnitř) dialogu O aplikaci
    changelog_dialog = build_changelog_dialog()
    with ui.dialog() as dialog, ui.card().classes("about-dialog"):
        ui.button(icon="close", color=None, on_click=dialog.close).props(
            f'flat dense round aria-label="{tr("Zavřít")}"'
        ).classes("about-close")

        # Produkt: logo, název, verze a krátký popis
        with ui.element("div").classes("about-hero"):
            ui.icon("candlestick_chart").classes("about-logo")
            ui.label("TickView").classes("about-name")
            ui.label(tr("Verze {version}").format(version=__version__)).classes("about-version")
            # Pevná mezera (\u00a0) drží pomlčku na konci řádku
            ui.label(
                tr("Burzovní a krypto grafy ve stylu TradingView\u00a0– pouze pro čtení, bez obchodování.")
            ).classes("about-description")

        with ui.element("div").classes("about-tiles"):
            about_tile("auto_awesome", tr("Seznam změn"), tr("Co přinesly nové verze"), on_click=changelog_dialog.open)
            about_tile("language", tr("Web projektu"), tr("Představení a instalace"), WEB_URL)
            about_tile("code", tr("Zdrojový kód"), "GitHub", GITHUB_URL)
            about_tile("bug_report", tr("Nahlásit chybu"), "GitHub Issues", ISSUES_URL)
            # Prostředí, ve kterém aplikace běží: potřeba je jen při hlášení chyb, proto je sbalené
            summary = f"{system_name()} · Python {platform.python_version()}"
            with ui.expansion(tr("Technické údaje")).classes("about-system") as system_details:
                with system_details.add_slot("header"):
                    tile_content("memory", tr("Technické údaje"), summary)
                for label, value in system_rows():
                    with ui.element("div").classes("about-system-row"):
                        ui.label(tr(label)).classes("about-note")
                        ui.label(value).classes("about-system-value")

        # Patička: autor, kontakt a licence
        with ui.element("div").classes("about-footer"):
            ui.label("© 2026 Svopex").classes("about-copyright")
            ui.link("svopex.eu", AUTHOR_URL, new_tab=True)
            # mailto: otevře poštovního klienta, nová záložka by zůstala prázdná
            ui.link(tr("Poslat e-mail"), f"mailto:{CONTACT_EMAIL}")
            ui.link("Apache License 2.0", LICENSE_URL, new_tab=True)
    return dialog
