// Formulaires de décision (KAN-13), d'anomalie (KAN-42), d'adéquation (KAN-43) et de note sur grille (KAN-47) : les refus
// 400 (règle non respectée) et 409 (conflit de concurrence), ainsi que l'échec 503 d'une relance de détection, renvoient
// le bloc avec son message. Limité à ces formulaires ET aux réponses de l'application (en-tête
// ``X-Mafoa-Fragment``) : une page d'erreur d'un proxy ou d'un équilibreur n'est jamais insérée,
// et les autres requêtes htmx gardent le comportement par défaut (aucun remplacement sur erreur).
document.addEventListener("htmx:beforeSwap", function (evt) {
  var xhr = evt.detail.xhr;
  var status = xhr.status;
  if (status !== 400 && status !== 409 && status !== 503) {
    return;
  }
  if (xhr.getResponseHeader("X-Mafoa-Fragment") !== "1") {
    return;
  }
  // htmx 2 : ``detail.elt`` est la cible ; l'élément qui a émis la requête est dans
  // ``requestConfig.elt``.
  var source = (evt.detail.requestConfig && evt.detail.requestConfig.elt) || evt.detail.elt;
  var cible =
    source &&
    source.closest &&
    source.closest(
      "[data-decision-form], [data-anomalie-form], [data-relancer-detection], " +
        "[data-adequation-form], [data-adequation-confirmation], [data-note-grille-form]"
    );
  if (cible) {
    evt.detail.shouldSwap = true;
    evt.detail.isError = false;
  }
});
