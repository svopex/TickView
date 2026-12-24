"""Anglické překlady UI: každý modul balíčku definuje slovník EN (český text => překlad).

Moduly jsou rozdělené podle částí aplikace (hlavní okno, replay, indikátory, …);
slučuje je tickview.i18n.catalog(). Klíč musí přesně odpovídat českému textu
v kódu včetně zástupných symbolů {jmeno}, které musí zůstat i v překladu.
Překlady vlastních indikátorů sem nepatří, mají je u sebe (Indicator.translations).
"""
