/* Stage 6 Quality tab: fix links.

   A gap's fix is a link (.erw-rq-go) carrying where the fix is made: data-rq-stage (1-6) and, for
   Stage 6, data-rq-target (a section id, "fields", "claims", "exhibits", "questions", "sections" or
   "add-section:<title>"). A click opens that stage tab or that editor tab and scrolls to the place.
   Plain script, no Dash callback per gap (docs/perf/README.md). It changes no data. */
(function () {
  const EDITOR_TAB = { fields: "View & fields", claims: "Claims", exhibits: "Exhibits", questions: "Key questions" };

  function openEditorTab(label) {
    const links = document.querySelectorAll("#rep-tabs .nav-link, .erw-rep-tabs .nav-link");
    for (const a of links) {
      if (a.textContent.trim() === label) { a.click(); return true; }
    }
    return false;
  }

  function openStage(n) {
    const tabs = document.querySelectorAll("#research-stage-tabs .erw-step");
    const tab = tabs[n - 1];
    if (tab) { tab.click(); window.scrollTo({ top: 0, behavior: "smooth" }); }
  }

  function flash(el) {
    if (!el) { return; }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.add("erw-rq-flash");
    setTimeout(function () { el.classList.remove("erw-rq-flash"); }, 1600);
  }

  document.addEventListener("click", function (ev) {
    const link = ev.target.closest ? ev.target.closest(".erw-rq-go") : null;
    if (!link) { return; }
    ev.preventDefault();
    const stage = parseInt(link.getAttribute("data-rq-stage") || "6", 10);
    const target = link.getAttribute("data-rq-target") || "";
    if (stage !== 6) { openStage(stage); return; }
    if (EDITOR_TAB[target]) { openEditorTab(EDITOR_TAB[target]); return; }
    openEditorTab("Write");
    setTimeout(function () {
      if (target.indexOf("add-section:") === 0) {
        const box = document.getElementById("rep-new-title");
        if (box) {
          const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
          setter.call(box, target.slice("add-section:".length));
          box.dispatchEvent(new Event("input", { bubbles: true }));
          flash(box);
          box.focus();
        }
      } else if (target && target !== "sections") {
        flash(document.getElementById("rep-sec-" + target));
      }
    }, 150);
  });
})();
