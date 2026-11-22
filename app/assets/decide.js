/* Accept, Reject, Remove and Save edit answer at once.

   The moment one of those buttons is clicked, its button holder is marked "saving" (the buttons give way
   to "Accepted · saving…", styles in stage2.css), while the server records the decision and sends back
   the rows that changed. Covers the Stage 2 rows (.erw-s2-acts) and every stage's agent-panel cards
   (.erw-ap-actions). Nothing here decides anything: it only shows that the click was taken.

   The mark is removed as soon as the list the button sits in changes (the server's answer has arrived),
   or when the page is idle again after the click (the decision failed and its message is shown), or
   after 20 s at the latest, so buttons can never stay hidden. */
(function () {
  const LISTS = "#s2-sections-peers, #s2-sections, .erw-ap-list";
  const ROWS = ".erw-s2-item, .erw-ap-card";
  let marked = [];
  let sawBusy = false;
  let timer = null;

  function clear() {
    marked.forEach(function (el) {
      el.className = el.className.replace(/\s*erw-saving(-\w+)?/g, "");
      const row = el.closest(ROWS);
      if (row) { row.className = row.className.replace(/\s*erw-row-saving/g, ""); }
    });
    marked = [];
    sawBusy = false;
    if (timer) { clearTimeout(timer); timer = null; }
  }

  function what(button) {
    const id = button.id || "";
    if (id.indexOf('"d":"accepted"') >= 0 || id.indexOf('"act":"accept"') >= 0) { return "accepted"; }
    if (id.indexOf('"d":"rejected"') >= 0 || id.indexOf('"act":"reject"') >= 0) { return "rejected"; }
    if (id.indexOf('"act":"edit"') >= 0) { return "edited"; }
    if (id.indexOf("s2-remove") >= 0) { return "removed"; }
    return null;
  }

  document.addEventListener("click", function (e) {
    const button = e.target && e.target.closest ? e.target.closest("button, .dropdown-item") : null;
    if (!button) { return; }
    const holder = button.closest(".erw-s2-acts, .erw-ap-actions");
    const kind = holder && what(button);
    if (!kind || holder.className.indexOf("erw-saving") >= 0) { return; }
    holder.className += " erw-saving erw-saving-" + kind;
    const row = holder.closest(ROWS);
    if (row) { row.className += " erw-row-saving"; }
    marked.push(holder);
    sawBusy = false;
    if (timer) { clearTimeout(timer); }
    timer = setTimeout(clear, 20000);
  });

  // the server's answer: the list holding a marked row was redrawn
  new MutationObserver(function (records) {
    if (!marked.length) { return; }
    for (let i = 0; i < records.length; i++) {
      const t = records[i].target;
      const el = t && t.nodeType === 1 ? t : (t && t.parentElement);
      if (el && el.closest && el.closest(LISTS)) { clear(); return; }
    }
  }).observe(document.documentElement, { childList: true, subtree: true, characterData: true });

  // a decision that failed changes no list: clear when the page has been busy and is idle again
  setInterval(function () {
    if (!marked.length) { return; }
    const busy = document.title === "Updating...";
    if (busy) { sawBusy = true; } else if (sawBusy) { clear(); }
  }, 150);
})();
