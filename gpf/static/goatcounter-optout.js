// Bouton de refus du comptage dans le pied de page. GoatCounter n'envoie rien quand
// la clé locale « skipgc » vaut « t » ; le bouton pose ou retire cette clé. Sans
// stockage local, pas de bouton : le refus ne pourrait pas être retenu.
(function () {
  var f = document.querySelector('footer'), k = 'skipgc';
  try { localStorage.getItem(k); } catch (e) { return; }
  var b = document.createElement('button');
  b.type = 'button';
  b.className = 'gc-optout';
  function maj() {
    b.textContent = localStorage.getItem(k) === 't'
      ? 'Réactiver le comptage' : 'Ne plus compter mes visites';
  }
  b.addEventListener('click', function () {
    try {
      if (localStorage.getItem(k) === 't') localStorage.removeItem(k);
      else localStorage.setItem(k, 't');
    } catch (e) {}
    maj();
  });
  maj();
  f.append(' ', b);
})();
