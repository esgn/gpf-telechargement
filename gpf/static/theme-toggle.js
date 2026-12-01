// Bouton #theme-toggle : bascule entre thème clair et sombre, et mémorise le choix.
(function () {
  var b = document.getElementById('theme-toggle');
  b.addEventListener('click', function () {
    var r = document.documentElement,
        cur = r.dataset.theme ||
              (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'),
        next = cur === 'dark' ? 'light' : 'dark';
    r.dataset.theme = next;
    try { localStorage.setItem('theme', next); } catch (e) {}
  });
})();
