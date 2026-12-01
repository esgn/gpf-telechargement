// Boutons « Copier » de l'encart cloud-native : un seul écouteur pour tous, via
// window.__gpfCopy (code-copy.js). Le clic copie l'URL au lieu de suivre le lien,
// qui sert à l'afficher au survol.
document.addEventListener('click', function (e) {
  var b = e.target.closest('.cloud-copy');
  if (!b) return;
  e.preventDefault();
  window.__gpfCopy(b.getAttribute('href'), function () {
    var o = b.textContent;
    b.textContent = 'Copié';
    b.classList.add('cloud-copied');
    setTimeout(function () {
      b.textContent = o;
      b.classList.remove('cloud-copied');
    }, 1200);
  });
});
