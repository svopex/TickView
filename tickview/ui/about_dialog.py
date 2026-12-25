"""Dialog O aplikaci: produkt a verze, tlačítka s odkazy, údaje o aplikaci a počítači
(services/system_info.py), historie změn podle verzí (CHANGELOG.md) a kopírování údajů."""

import asyncio
import base64
from typing import Awaitable, Callable

from nicegui import ui

from tickview import __version__
from tickview.config import PROJECT_ROOT
from tickview.i18n import get_language, tr
from tickview.services.system_info import InfoRow, app_rows, computer_rows, is_mac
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
        return tr("Historii změn se nepodařilo načíst.")
    # Nadpis souboru a úvodní věta jsou jen pro GitHub; dialog má vlastní titulek,
    # proto se zobrazí až od první sekce verze („## 0.1.0 …“)
    _, sep, versions = text.partition("\n## ")
    return f"## {versions}" if sep else text


def build_changelog_dialog() -> ui.dialog:
    """Vytvoří (zavřený) dialog s historií změn podle verzí; otevírá se z dialogu O aplikaci."""
    with ui.dialog() as dialog, ui.card().classes("tv-settings changelog-dialog"):
        settings_header(dialog, tr("Historie změn"))
        with ui.column().classes("changelog-content w-full"):
            ui.markdown(changelog_text(get_language())).classes("tv-markdown")
        with ui.row().classes("tv-settings-actions w-full"):
            ui.space()
            ui.button(tr("Zavřít"), color=None, on_click=dialog.close).props("flat no-caps").classes("tv-btn-cancel")
    return dialog


def badge(icon: str, color: str) -> None:
    """Vykreslí bílou ikonu v barevném čtverečku.

    Parametry:
        icon: ikona Material Icons.
        color: barva čtverečku (přípona CSS třídy about-badge-<color>).
    """
    ui.icon(icon).classes(f"about-badge about-badge-{color}")


def link_tile(icon: str, color: str, title: str, url: str) -> None:
    """Vykreslí tlačítko s odkazem: ikona a pod ní název.

    Parametry:
        icon, color: ikona (viz badge).
        title: název (už přeložený).
        url: cíl odkazu; web se otevře v nové záložce, mailto: v poštovním klientovi
            (nová záložka by zůstala prázdná).
    """
    target = "" if url.startswith("mailto:") else ' target="_blank" rel="noopener"'
    with ui.element("a").props(f'href="{url}"{target}').classes("about-panel about-tile"):
        badge(icon, color)
        ui.label(title)


def info_box(icon: str, color: str, title: str, rows: list[InfoRow]) -> None:
    """Vykreslí box s údaji: nadpis s ikonou a řádky popisek – hodnota · doplněk.

    Parametry:
        icon, color: ikona nadpisu (viz badge).
        title: nadpis (už přeložený).
        rows: řádky údajů.
    """
    with ui.element("div").classes("about-panel about-box"):
        with ui.element("div").classes("about-box-title"):
            badge(icon, color)
            ui.label(title)
        with ui.element("div").classes("about-box-rows"):
            for row in rows:
                ui.label(row.label).classes("about-muted")
                with ui.element("div").classes("about-value"):
                    ui.label(row.value)
                    if row.detail:
                        ui.label(f" · {row.detail}").classes("about-muted")


def info_text(boxes: list[tuple[str, list[InfoRow]]]) -> str:
    """Údaje dialogu jako text ke zkopírování (např. do hlášení chyby).

    Parametry:
        boxes: dvojice (nadpis boxu, řádky údajů).
    """
    parts = [f"TickView {__version__}"]
    parts += ["\n".join([title, *(row.text() for row in rows)]) for title, rows in boxes]
    return "\n\n".join(parts)


def build_about_dialog() -> Callable[[], Awaitable[None]]:
    """Vytvoří (zavřený) dialog O aplikaci v aktuálním kontextu stránky.

    Vrací obsluhu, která dialog naplní údaji a otevře – pro klik na název aplikace
    a ikonu (i) dole v pravé svislé liště.
    """
    # Historie změn je samostatný dialog vedle (ne uvnitř) dialogu O aplikaci
    changelog_dialog = build_changelog_dialog()

    async def open_dialog() -> None:
        # Údaje se zjišťují až při otevření a mimo smyčku událostí: poprvé spouští
        # systémové příkazy, které nesmí zdržet načtení stránky (dál jdou z paměti)
        app_info, computer_info = await asyncio.gather(asyncio.to_thread(app_rows), asyncio.to_thread(computer_rows))
        app_title = tr("Aplikace")
        computer_title = tr("Tento Mac") if is_mac() else tr("Tento počítač")
        boxes.clear()
        with boxes:
            info_box("candlestick_chart", "blue", app_title, app_info)
            info_box("monitor", "indigo", computer_title, computer_info)
        copy_button.props["data-copy-text"] = info_text([(app_title, app_info), (computer_title, computer_info)])
        dialog.open()

    with ui.dialog() as dialog, ui.card().classes("about-dialog"):
        ui.label(tr("O aplikaci TickView")).classes("about-titlebar")

        with ui.element("div").classes("about-body"):
            # Produkt: logo, název, verze, krátký popis a licence
            with ui.element("div").classes("about-product"):
                ui.icon("candlestick_chart").classes("about-logo")
                with ui.element("div"):
                    ui.label("TickView").classes("about-name")
                    ui.label(tr("Verze {version}").format(version=__version__)).classes("about-version")
                    ui.label(
                        tr("Burzovní a krypto grafy ve stylu TradingView – pouze pro čtení, bez obchodování.")
                    ).classes("about-muted")
                    with ui.element("div").classes("about-muted about-value"):
                        ui.label("© 2026 Svopex · ")
                        ui.link("Apache License 2.0", LICENSE_URL, new_tab=True).classes("about-license")

            with ui.element("div").classes("about-tiles"):
                link_tile("language", "blue", tr("Web aplikace"), WEB_URL)
                link_tile("code", "gray", tr("Zdrojový kód"), GITHUB_URL)
                link_tile("bug_report", "red", tr("Nahlásit chybu"), ISSUES_URL)
                link_tile("person", "purple", tr("Web autora"), AUTHOR_URL)
                link_tile("mail", "green", tr("Napsat e-mail"), f"mailto:{CONTACT_EMAIL}")

            # Boxy s údaji naplní open_dialog
            boxes = ui.element("div").classes("about-boxes")

        with ui.element("div").classes("about-actions"):
            ui.button(tr("Historie změn"), color=None, on_click=changelog_dialog.open).props(
                "unelevated no-caps"
            ).classes("about-btn-secondary")
            # Text (data-copy-text) kopíruje static/copy_text.js přímo v prohlížeči
            copy_button = ui.button(tr("Kopírovat informace"), color=None).props("unelevated no-caps").classes(
                "about-btn-secondary"
            )
            ui.button("OK", color=None, on_click=dialog.close).props("unelevated no-caps autofocus").classes(
                "about-btn-ok"
            )
    return open_dialog
