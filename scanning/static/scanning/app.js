(function () {
  "use strict";

  function setHidden(element, hidden) {
    if (hidden) {
      element.setAttribute("hidden", "");
    } else {
      element.removeAttribute("hidden");
    }
  }

  // Regelformular: Intervall/Uhrzeit nur beim passenden Zeitplan zeigen
  document.querySelectorAll("[data-schedule-source]").forEach(function (source) {
    var form = source.closest("form");
    if (!form) return;
    var groups = form.querySelectorAll("[data-when]");
    function syncSchedule() {
      groups.forEach(function (group) {
        setHidden(group, group.getAttribute("data-when") !== source.value);
      });
    }
    source.addEventListener("change", syncSchedule);
    syncSchedule();
  });

  // Gmail-Formular: App-Passwort oder OAuth2-Felder einblenden
  document.querySelectorAll("[data-mode-source]").forEach(function (source) {
    var form = source.closest("form");
    if (!form) return;
    var groups = form.querySelectorAll("[data-mode-group]");
    function syncMode() {
      groups.forEach(function (group) {
        var visible = group.getAttribute("data-mode-group") === source.value;
        setHidden(group, !visible);
        group.querySelectorAll("input, select, textarea, button").forEach(function (input) {
          input.disabled = !visible;
        });
      });
    }
    source.addEventListener("change", syncMode);
    syncMode();
  });

  // Regelformular: Halbautomatischer Modus führt Scans als PDF zusammen
  document.querySelectorAll("[data-mode-choice]").forEach(function (source) {
    var form = source.closest("form");
    if (!form) return;
    var format = form.querySelector("[name='format']");
    if (!format) return;
    function syncFormat() {
      var semi = source.value === "semi";
      Array.prototype.forEach.call(format.options, function (option) {
        option.disabled = semi && option.value !== "pdf";
      });
      if (semi) format.value = "pdf";
    }
    source.addEventListener("change", syncFormat);
    syncFormat();
  });

  // Bestätigung vor kritischen Aktionen
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm(form.getAttribute("data-confirm"))) {
        event.preventDefault();
      }
    });
  });

  // Laufende Formularaktionen sichtbar machen (z. B. Testscan)
  document.querySelectorAll("form[data-busy-form]").forEach(function (form) {
    form.addEventListener("submit", function () {
      form.querySelectorAll("[data-busy-show]").forEach(function (element) {
        setHidden(element, false);
      });
      form.querySelectorAll("button[data-busy-label]").forEach(function (button) {
        button.disabled = true;
        button.textContent = button.getAttribute("data-busy-label");
      });
    });
  });

  // Vorgangsstatus live verfolgen, bis der Auftrag abgeschlossen ist
  var TONES = { sent: "ok", failed: "error", running: "live", sending: "live", review: "review", queued: "idle" };

  document.querySelectorAll("[data-job-status]").forEach(function (box) {
    if (box.getAttribute("data-job-done") === "1") return;
    var url = box.getAttribute("data-job-url");
    if (!url) return;

    var liveStatus = box.querySelector("[data-live-status]");
    var liveDetail = box.querySelector("[data-live-detail]");
    var liveError = box.querySelector("[data-live-error]");
    var livePill = box.querySelector("[data-live-pill]");
    var liveLog = document.querySelector("[data-live-log]");

    function render(data) {
      if (liveStatus) liveStatus.textContent = data.status_label || data.status;
      if (liveDetail) liveDetail.textContent = data.detail || "";
      if (livePill) livePill.className = "pill pill--" + (TONES[data.status] || "idle");
      if (liveError) {
        if (data.error) {
          liveError.textContent = data.error;
          setHidden(liveError, false);
        } else {
          setHidden(liveError, true);
        }
      }
      if (liveLog && typeof data.log === "string" && data.log !== liveLog.textContent) {
        liveLog.textContent = data.log;
        liveLog.scrollTop = liveLog.scrollHeight;
      }
    }

    function poll() {
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (data) {
          render(data);
          if (!data.active) {
            // Seite neu laden, damit Dateien, Protokoll und Fehler final erscheinen
            window.location.reload();
            return;
          }
          window.setTimeout(poll, 1500);
        })
        .catch(function () {
          window.setTimeout(poll, 4000);
        });
    }

    window.setTimeout(poll, 1200);
  });
})();


(function () {
  const panel = document.querySelector("[data-selection]");
  const boxes = Array.from(document.querySelectorAll("[data-draft]"));
  const selected = () => boxes.filter(box => box.checked);
  if (panel) {
    const all = panel.querySelector("[data-all-drafts]");
    const update = () => {
      const n = selected().length;
      panel.hidden = !boxes.length;
      all.checked = n === boxes.length;
      all.indeterminate = n > 0 && n < boxes.length;
      panel.querySelector("[data-count]").textContent = n + " ausgewählt";
      panel.querySelector("[data-selection-actions]").hidden = !n;
    };
    all.addEventListener("change", () => {
      boxes.forEach(box => { box.checked = all.checked; });
      update();
    });
    boxes.forEach(box => box.addEventListener("change", update));
    update();
  }
  document.querySelectorAll("[data-rule-approval], [data-edit-drafts]").forEach(form => {
    form.addEventListener("submit", event => {
      const bulk = panel && panel.contains(form);
      const ids = bulk ? selected().map(box => box.value) : [form.elements.draft.value];
      const rule = form.elements.rule;
      const question = rule
        ? ids.length + " Entwurf/Entwürfe einzeln per Gmail senden an " + (rule.dataset.target || rule.selectedOptions[0].text) + "?"
        : "Empfänger in " + ids.length + " Entwurf/Entwürfen ersetzen? Es wird nichts gesendet.";
      if (!ids.length || !window.confirm(question)) {
        event.preventDefault();
        return;
      }
      if (bulk) {
        form.querySelectorAll("input[name=draft]").forEach(el => el.remove());
        ids.forEach(id => {
          const field = document.createElement("input");
          field.type = "hidden";
          field.name = "draft";
          field.value = id;
          form.appendChild(field);
        });
      }
    });
  });
})();
