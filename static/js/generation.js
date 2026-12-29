// Génération de listes PDF et de courriers (KAN-49) : boutons désactivés après le premier clic,
// pour éviter une double génération. Aucun script en ligne (CSP). Le téléchargement laisse la
// page en place : les boutons sont réactivés après un délai (le serveur refuse de toute façon
// une seconde génération simultanée, verrou par utilisateur et par poste).
(function () {
  var DELAI_MS = 15000;

  function occuper(elements) {
    elements.forEach(function (el) {
      el.setAttribute("aria-disabled", "true");
      el.setAttribute("data-generation-en-cours", "");
      if (el.tagName === "BUTTON") el.disabled = true;
    });
    window.setTimeout(function () {
      elements.forEach(function (el) {
        el.removeAttribute("aria-disabled");
        el.removeAttribute("data-generation-en-cours");
        if (el.tagName === "BUTTON") el.disabled = false;
      });
    }, DELAI_MS);
  }

  // Formulaires de courriers : désactivés après l'envoi (le bouton cliqué, qui porte le numéro
  // de dossier, a déjà été pris en compte par le navigateur).
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("form[data-generation]")) return;
    if (form.hasAttribute("data-generation-envoye")) {
      event.preventDefault();
      return;
    }
    form.setAttribute("data-generation-envoye", "");
    var boutons = Array.prototype.slice.call(form.querySelectorAll("button[type=submit]"));
    window.setTimeout(function () {
      occuper(boutons);
      window.setTimeout(function () {
        form.removeAttribute("data-generation-envoye");
      }, DELAI_MS);
    }, 0);
  });

  // Liens de listes PDF : un second clic est ignoré pendant la génération.
  document.addEventListener("click", function (event) {
    var lien = event.target.closest && event.target.closest("a[data-generation]");
    if (!lien) return;
    if (lien.hasAttribute("data-generation-en-cours")) {
      event.preventDefault();
      return;
    }
    window.setTimeout(function () {
      occuper([lien]);
    }, 0);
  });
})();
