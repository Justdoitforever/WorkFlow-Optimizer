/* Stage approval: the page moves the next-step bar and the checklist ask for (app/components/next_step.py).

   Nothing here decides or saves anything. It only moves around the page, in plain script so that no
   callback is added (docs/perf/README.md):

   * data-erw-goto="2"        open that stage's tab
   * data-erw-fix="agent"     open the stage's agent panel (its suggestions) and scroll to it
   * data-erw-fix="work"      scroll to the stage's work area
   * data-erw-fix="checklist" open the approval checklist in the bar
   * data-erw-fix="redraft"   show the bar's "New draft" button (under More actions if need be)
   * data-erw-more            show or hide the bar's less-used actions

   It also copies the bar's summary ("3 of 5 done", "Ready to approve") into the stage header's pill,
   so the header and the bar always say the same thing. */
(function () {
  function panelOf(el) { return el.closest(".erw-stage-panel"); }

  function flash(el) {
    if (!el) { return; }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.remove("erw-fix-target");
    void el.offsetWidth;  // restart the animation
    el.classList.add("erw-fix-target");
  }

  function gotoStage(n) {
    const tabs = document.querySelectorAll(".erw-steps .tab");
    const tab = tabs[n - 1];
    if (!tab) { return; }
    tab.click();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function fix(panel, what) {
    if (!panel) { return; }
    const gate = panel.querySelector(".erw-gate");
    if (what === "agent") {
      const toggle = panel.querySelector(".erw-agent-toggle");
      if (toggle && !toggle.classList.contains("open")) { toggle.click(); }
      flash(panel.querySelector(".erw-stage-card"));
    } else if (what === "work") {
      flash(panel.querySelector(".erw-workspace .erw-card"));
    } else if (what === "checklist") {
      const list = gate && gate.querySelector(".erw-apv-box");
      if (!list) { return; }
      list.open = true;
      list.classList.remove("erw-flash");
      void list.offsetWidth;
      list.classList.add("erw-flash");
      gate.scrollIntoView({ behavior: "smooth", block: "end" });
    } else if (what === "redraft" && gate) {
      const button = gate.querySelector(".erw-act-new-draft");
      if (button) { button.style.display = "inline-flex"; flash(button); }
    }
  }

  document.addEventListener("click", function (e) {
    const el = e.target && e.target.closest
      ? e.target.closest("[data-erw-goto], [data-erw-fix], [data-erw-more]") : null;
    if (!el) { return; }
    if (el.dataset.erwGoto) { gotoStage(parseInt(el.dataset.erwGoto, 10)); return; }
    if (el.dataset.erwFix) { fix(panelOf(el), el.dataset.erwFix); return; }
    const gate = el.closest(".erw-gate");
    if (gate) { gate.classList.toggle("erw-more-open"); }
  });

  // header pill <- the bar's summary, whenever a bar is redrawn
  function mirror(summary) {
    const panel = panelOf(summary);
    const pill = panel && panel.querySelector(".erw-apv-pill");
    if (!pill) { return; }
    const next = summary.querySelector(".erw-next");
    const text = pill.querySelector(".erw-apv-pill-text");
    const label = next ? next.dataset.summary : "";
    text.textContent = label ? "Approval: " + label : "Approval checklist";
    pill.dataset.state = next ? next.dataset.state : "";
    // a redrawn bar starts from its own state again
    const gate = summary.closest(".erw-gate");
    const draft = gate && gate.querySelector(".erw-act-new-draft");
    if (draft) { draft.style.display = ""; }
  }

  const watched = new WeakSet();
  const observer = new MutationObserver(function (records) {
    const seen = new Set();
    records.forEach(function (r) { seen.add(r.target.closest(".erw-gate-summary")); });
    seen.forEach(function (s) { if (s) { mirror(s); } });
  });
  function watch() {
    document.querySelectorAll(".erw-gate-summary").forEach(function (s) {
      if (watched.has(s)) { return; }
      watched.add(s);
      observer.observe(s, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-state", "data-summary"] });
      mirror(s);
    });
  }
  // the page is drawn after this script loads, and again when the layout is replaced
  setInterval(watch, 1500);
  document.addEventListener("DOMContentLoaded", watch);
})();
