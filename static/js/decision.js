// Formulaires de décision (KAN-13) et d'anomalie (KAN-42) : les refus 400 (règle non respectée)
// et 409 (conflit de concurrence), ainsi que l'échec 503 d'une relance de détection, renvoient
// le bloc avec son message. Limité à ces formulaires : les autres requêtes htmx gardent le
// comportement par défaut (aucun remplacement sur erreur).
document.addEventListener("htmx:beforeSwap", function (evt) {
  var status = evt.detail.xhr.status;
  // htmx 2 : ``detail.elt`` est la cible ; l'élément qui a émis la requête est dans
  // ``requestConfig.elt``.
  var source = (evt.detail.requestConfig && evt.detail.requestConfig.elt) || evt.detail.elt;
  var cible =
    source &&
    source.closest &&
    source.closest("[data-decision-form], [data-anomalie-form], [data-relancer-detection]");
  if ((status === 400 || status === 409 || status === 503) && cible) {
    evt.detail.shouldSwap = true;
    evt.detail.isError = false;
  }
});
