// Boutons « Copier » (data-copier="<id du champ>") et « Imprimer » (data-imprimer) — KAN-18.
// Aucun script en ligne (CSP) ; sans JavaScript, le champ reste sélectionnable à la main.
document.addEventListener("click", function (event) {
  var bouton = event.target.closest && event.target.closest("[data-copier], [data-imprimer]");
  if (!bouton) return;
  if (bouton.hasAttribute("data-imprimer")) {
    window.print();
    return;
  }
  var champ = document.getElementById(bouton.getAttribute("data-copier"));
  if (!champ) return;
  var etat = document.getElementById(champ.id + "-etat");
  var signaler = function () {
    if (etat) etat.textContent = bouton.getAttribute("data-copie-ok") || "";
  };
  champ.select();
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(champ.value).then(signaler, function () {});
  } else if (document.execCommand && document.execCommand("copy")) {
    signaler();
  }
});
