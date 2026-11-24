// Searchable dropdowns (dcc.Dropdown, Dash 4): once open, typing goes into the search field.
//
// Dash 4's dropdown opens a popover with its own search field but leaves the focus on the dropdown's
// button. Typed letters still reach the dropdown's own key handler, but text that arrives without key
// events (dictation, IME composition, paste, browser automation) goes nowhere until the field is
// clicked, and nothing shows that the field takes input: the Stage 3 line editor's line picker in the
// ADBE dress rehearsal. So when any dropdown on any page opens (click, Enter, Space, arrow down), the
// focus moves into its search field.
(function () {
  "use strict";

  function openSearch() {
    var open = document.querySelectorAll(".dash-dropdown-content[data-state='open'] .dash-dropdown-search");
    return open.length ? open[open.length - 1] : null;
  }

  function focusSearchSoon(tries) {
    var field = openSearch();
    if (field) {
      if (document.activeElement !== field) field.focus();
      return;
    }
    if (tries > 0) window.setTimeout(function () { focusSearchSoon(tries - 1); }, 30);
  }

  function dropdownButton(el) {
    return el && el.closest ? el.closest("button.dash-dropdown") : null;
  }

  function afterOpening(btn) {
    window.setTimeout(function () {
      if (btn.getAttribute("aria-expanded") === "true") focusSearchSoon(10);
    }, 0);
  }

  document.addEventListener(
    "click",
    function (e) {
      var btn = dropdownButton(e.target);
      if (btn) afterOpening(btn);
    },
    true
  );

  document.addEventListener(
    "keydown",
    function (e) {
      var btn = dropdownButton(e.target);
      if (btn && (e.key === "Enter" || e.key === " " || e.key === "ArrowDown")) afterOpening(btn);
    },
    true
  );
})();
