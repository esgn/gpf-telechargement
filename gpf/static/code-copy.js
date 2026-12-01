// Ajoute un bouton « Copier » à chaque bloc de code. Définit aussi
// window.__gpfCopy(txt, onDone), la copie presse-papiers partagée avec l'encart
// cloud-native (cloud-copy.js) ; présent sur chaque page, il existe toujours au clic.
(function () {
  window.__gpfCopy = function (txt, onDone) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(onDone, function () {});
    } else {
      // Sans API Clipboard : copie depuis un textarea invisible.
      var t = document.createElement('textarea');
      t.value = txt;
      t.style.position = 'fixed';
      t.style.opacity = '0';
      document.body.appendChild(t);
      t.focus();
      t.select();
      try { document.execCommand('copy'); onDone(); } catch (e) {}
      document.body.removeChild(t);
    }
  };

  function enhance() {
    document.querySelectorAll('pre>code').forEach(function (code) {
      var pre = code.parentNode;
      if (pre.parentNode && pre.parentNode.classList.contains('code-wrap')) return;
      var wrap = document.createElement('div');
      wrap.className = 'code-wrap';
      pre.parentNode.insertBefore(wrap, pre);
      wrap.appendChild(pre);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'code-copy';
      btn.title = 'Copier';
      btn.setAttribute('aria-label', 'Copier le code');
      btn.addEventListener('click', function () {
        window.__gpfCopy(code.textContent, function () {
          btn.classList.add('copied');
          setTimeout(function () { btn.classList.remove('copied'); }, 1200);
        });
      });
      wrap.appendChild(btn);
    });
  }

  if (document.readyState !== 'loading') enhance();
  else document.addEventListener('DOMContentLoaded', enhance);
})();
