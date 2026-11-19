/* Stage 2 "Show in app": switch the section to its Items tab, then scroll to and flash the item. */
window.dash_clientside = Object.assign({}, window.dash_clientside, {
  erw: Object.assign({}, (window.dash_clientside || {}).erw, {
    s2Goto: function () {
      const t = window.dash_clientside.callback_context.triggered;
      if (!t || !t.length || !t[0].value) { return window.dash_clientside.no_update; }
      let id;
      try { id = JSON.parse(t[0].prop_id.replace(/\.n_clicks$/, "")); } catch (e) { return window.dash_clientside.no_update; }
      setTimeout(function () {
        const el = document.getElementById("s2item-" + id.item);
        if (!el) { return; }
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.classList.remove("erw-s2-flash");
        void el.offsetWidth;  /* restart the animation */
        el.classList.add("erw-s2-flash");
      }, 150);
      return "items";
    }
  })
});
