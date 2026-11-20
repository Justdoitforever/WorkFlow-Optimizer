/* Agent panel keyboard review (app/components/agent_panel.py).
   j / k (or arrow down / up with no field focused): next / previous pending proposal in the open agent panel
   a: accept it · r: open its Reject menu, then 1-5 picks the reason · e: open / close its editor
   Keys are ignored while typing in a field, and with Ctrl / Alt / Cmd held. Collapsed groups are skipped. */
(function () {
  let currentId = null;
  let currentIndex = 0;

  function typing(el) {
    if (!el) { return false; }
    const tag = (el.tagName || "").toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable;
  }

  function cards() {
    return Array.prototype.filter.call(
      document.querySelectorAll(".erw-agent-panel .erw-ap-card-pending"),
      function (c) { return c.offsetParent !== null; }
    );
  }

  function current(list) {
    let i = list.findIndex(function (c) { return c.id === currentId; });
    if (i < 0) { i = Math.min(currentIndex, list.length - 1); }
    return i;
  }

  function select(list, i) {
    list.forEach(function (c) { c.classList.remove("erw-ap-kb"); });
    const c = list[i];
    if (!c) { return; }
    c.classList.add("erw-ap-kb");
    currentId = c.id;
    currentIndex = i;
    c.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function button(card, act) {
    return Array.prototype.find.call(card.querySelectorAll("button"), function (b) {
      return (b.id || "").indexOf('"act":"' + act + '"') >= 0;
    });
  }

  document.addEventListener("keydown", function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) { return; }
    const key = e.key;
    // an open Reject menu: digits pick the reason
    const menu = document.querySelector(".erw-ap-kb .dropdown-menu.show");
    if (menu && /^[1-9]$/.test(key)) {
      const items = menu.querySelectorAll(".dropdown-item:not(.dropdown-header)");
      const item = items[parseInt(key, 10) - 1];
      if (item) { e.preventDefault(); item.click(); }
      return;
    }
    if (["j", "k", "a", "r", "e", "ArrowDown", "ArrowUp"].indexOf(key) < 0) { return; }
    const list = cards();
    if (!list.length) { return; }
    let i = current(list);
    const marked = list[i] && list[i].classList.contains("erw-ap-kb");
    if (key === "j" || key === "ArrowDown" || key === "k" || key === "ArrowUp") {
      if (key.startsWith("Arrow") && !marked) { return; }  // arrows scroll the page until j / k starts review
      e.preventDefault();
      if (marked) { i += (key === "j" || key === "ArrowDown") ? 1 : -1; }
      select(list, Math.max(0, Math.min(list.length - 1, i)));
      return;
    }
    if (!marked) { select(list, i); return; }
    const card = list[i];
    e.preventDefault();
    if (key === "a") {
      const b = button(card, "accept");
      if (b) { b.click(); }
    } else if (key === "r") {
      const t = card.querySelector(".erw-ap-actions .dropdown-toggle");
      if (t) { t.click(); }
    } else if (key === "e") {
      const d = card.querySelector(".erw-ap-edit");
      const open = card.querySelector(".erw-ap-edit-open");
      if (d) { d.open = !d.open; } else if (open) { open.click(); }
    }
  });

  // after a decision the list re-renders: keep the highlight on the card now at the same position
  new MutationObserver(function () {
    if (!currentId || document.getElementById(currentId)) { return; }
    const list = cards();
    if (list.length) { select(list, Math.min(currentIndex, list.length - 1)); }
  }).observe(document.documentElement, { childList: true, subtree: true });
})();
