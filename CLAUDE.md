# Instrukce pro tento projekt

## Dokumentace

- `README.md` průběžně aktualizuj: při každé změně, která mění chování aplikace, ovládání,
  zobrazení v grafu, nastavení, strategii, export, spuštění nebo strukturu
  projektu, uprav odpovídající část `README.md` ve stejném commitu.
- Před commitem zkontroluj, zda `README.md` odpovídá změnám v commitu; pokud úprava není
  potřeba (refaktoring, testy, kosmetika), README neměň.
- `README.md` má nejvýš 500 řádků: piš stručně a přehledně pro člověka, detaily
  nepiš. Když se nová informace nevejde, zkrať nebo slouč jinou část.
- Při větších změnách (např. nový zdroj dat) aktualizuj i web `index.html` a `en/index.html`.
- Seznam změn `CHANGELOG.md` (česky) a `CHANGELOG.en.md` (anglicky, obsah 1:1)
  zobrazuje aplikace v dialogu O aplikaci → Historie změn. Každou změnu viditelnou
  pro uživatele zapiš stručně (jedna odrážka) do obou souborů pod aktuální verzi
  (`__version__` v `tickview/__init__.py`) ve stejném commitu.

## Vlastní indikátory

- Každý vlastní indikátor je samostatný adresář `tickview/indicators/custom/<id>/`
  s `indicator.py`, `locales.py` (anglické překlady jeho textů), testy v `tests/`
  a `README.md`; zdrojový kód originálu (Pine, MQL) je vždy v `source/`.
- `README.md` indikátoru (`tickview/indicators/custom/<id>/README.md`) je
  povinný, česky a stručně pro člověka, nejvýš 500 řádků. Při změně chování
  indikátoru ho aktualizuj ve stejném commitu.
- Nový indikátor vytvářej skillem `new-custom-indikator` (`.claude/skills/new-custom-indikator/`);
  strukturu adresářů hlídá `tests/test_custom_indicators.py`.

## Číslo verze

- Každý commit se změnou viditelnou pro uživatele zvyšuje číslo verze
  v `tickview/__init__.py` (`__version__`): oprava nebo drobná úprava = patch
  (0.1.0 → 0.1.1), nová funkce = minor (0.1.1 → 0.2.0). Commit bez viditelné
  změny (refaktoring, testy, dokumentace) verzi nemění.
- Nová verze = nová sekce `## <verze>` nahoře v obou changelozích (pod ní
  odrážky změn) a stejná hodnota `softwareVersion` v JSON-LD v `index.html`
  i `en/index.html`.
