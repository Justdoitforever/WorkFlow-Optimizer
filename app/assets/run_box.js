/* Research page run box: Ctrl+K (Cmd+K on a Mac) opens it, ready to type, from anywhere on the page. */
document.addEventListener("keydown", function (e) {
  if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || (e.key || "").toLowerCase() !== "k") { return; }
  const box = document.getElementById("research-find");
  if (!box) { return; }
  e.preventDefault();
  box.scrollIntoView({ block: "nearest" });
  if (box.getAttribute("aria-expanded") !== "true") { box.click(); }
  /* The menu (and its search field) renders after the click; put the cursor there so typing works. */
  setTimeout(function () {
    const search = document.querySelector(".dash-dropdown-search");
    if (search) { search.focus(); }
  }, 60);
});
