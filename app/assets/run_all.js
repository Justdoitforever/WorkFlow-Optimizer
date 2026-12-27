/* Run all card: the links of the "Needs your attention" list (app/components/run_all_panel.py).

   Nothing here decides or saves anything. A link only moves around the page, in plain script so that
   the list adds no callback per line (docs/perf/README.md):

   * data-erw-open="3"      open that stage's tab, then
   * data-erw-at="agent"    open the stage's suggestions (and scroll to data-erw-prop's card, if given)
   * data-erw-at="work"     scroll to the stage's work area
   * data-erw-at="inputs"   scroll to the stage's work area (uploads and inputs are there)
   * data-erw-at="checklist" open the approval checklist
   * data-erw-at="gate"     scroll to the approval bar */
(function () {
  function flash(el) {
    if (!el) { return; }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.remove("erw-fix-target");
    void el.offsetWidth;  // restart the animation
    el.classList.add("erw-fix-target");
  }

  function until(find, then, tries) {
    const found = find();
    if (found) { then(found); return; }
    if (tries <= 0) { then(null); return; }
    setTimeout(function () { until(find, then, tries - 1); }, 250);
  }

  function show(panel, at, prop) {
    const gate = panel.querySelector(".erw-gate");
    if (at === "agent") {
      const toggle = panel.querySelector(".erw-agent-toggle");
      if (toggle && !toggle.classList.contains("open")) { toggle.click(); }
      if (!prop) { flash(panel.querySelector(".erw-stage-card")); return; }
      // the suggestion's own card, once the list is drawn; the panel if it is filtered out
      until(
        function () { return document.getElementById("prop-" + prop); },
        function (card) { flash(card || panel.querySelector(".erw-stage-card")); },
        24
      );
    } else if (at === "checklist" && gate) {
      const list = gate.querySelector(".erw-apv-box");
      if (list) { list.open = true; }
      gate.scrollIntoView({ behavior: "smooth", block: "end" });
    } else if (at === "gate" && gate) {
      gate.scrollIntoView({ behavior: "smooth", block: "end" });
    } else {
      flash(panel.querySelector(".erw-workspace .erw-card") || panel);
    }
  }

  document.addEventListener("click", function (e) {
    const el = e.target && e.target.closest ? e.target.closest("[data-erw-open]") : null;
    if (!el) { return; }
    const n = parseInt(el.dataset.erwOpen, 10);
    const tab = document.querySelectorAll(".erw-steps .tab")[n - 1];
    if (!tab) { return; }
    const wasOpen = tab.classList.contains("tab--selected");
    if (!wasOpen) { tab.click(); }
    // the stage's panel is drawn after its tab opens
    setTimeout(function () {
      until(
        function () {
          const panel = document.querySelector(".erw-stage-panel");
          return panel && tab.classList.contains("tab--selected") ? panel : null;
        },
        function (panel) { if (panel) { show(panel, el.dataset.erwAt || "work", el.dataset.erwProp || ""); } },
        24
      );
    }, wasOpen ? 0 : 400);
  });
})();
