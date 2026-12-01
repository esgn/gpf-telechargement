// Dans <head> : applique le thème mémorisé avant l'affichage, pour éviter un flash.
// Sans choix mémorisé, le CSS suit la préférence du système.
try {
  var t = localStorage.getItem('theme');
  if (t) document.documentElement.dataset.theme = t;
} catch (e) {}
