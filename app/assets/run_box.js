/* Research page run box: Ctrl+K (Cmd+K on a Mac) opens it, ready to type, from anywhere on the page. */
document.addEventListener("keydown", function (e) {
  if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || (e.key || "").toLowerCase() !== "k") { return; }
  const box = document.getElementById("research-find");
  if (!box) { return; }
  e.preventDefault();
  box.scrollIntoView({ block: "nearest" });
  if (box.getAttribute("aria-expanded") !== "true") { box.click(); }
  /* The menu (and its search field) renders after the click, and the dropdown then focuses the selected
     run; put the cursor in the search field once it has settled, so typing goes there. */
  [60, 180, 350].forEach(function (ms) {
    setTimeout(function () {
      const search = document.querySelector(".dash-dropdown-search");
      if (search && document.activeElement !== search) { search.focus(); }
    }, ms);
  });
});
