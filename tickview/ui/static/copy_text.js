/* Kopírování textu do schránky: klik na prvek s atributem data-copy-text zkopíruje
   jeho hodnotu. Obsluhuje se přímo v prohlížeči, ne přes Python – zápis do schránky
   musí proběhnout v rámci gesta uživatele (Safari ho jinak odmítne). */
(function () {
  'use strict';

  document.addEventListener('click', (event) => {
    const source = event.target instanceof Element ? event.target.closest('[data-copy-text]') : null;
    if (!source) return;
    // copyToClipboard má náhradní způsob i pro stránku bez https (otevřenou z jiného počítače)
    const { copyToClipboard, Notify } = window.Quasar;
    copyToClipboard(source.dataset.copyText)
      .then(() => Notify.create({ message: tvTr('Zkopírováno do schránky'), type: 'positive' }))
      .catch(() => Notify.create({ message: tvTr('Zkopírování do schránky se nepodařilo'), type: 'negative' }));
  });
})();
