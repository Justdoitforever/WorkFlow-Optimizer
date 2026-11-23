/* The research-documents drop box (app/components/doc_store.py).

   Dropped or picked files are sent to the server one after another, each as an ordinary streamed form
   upload, and the box says which file is being sent or read. Nothing of a file is kept in the page:
   dcc.Upload read every dropped file into one base64 string and sent them all in one callback, which
   never came back for eight PDFs on a machine short of memory (docs/perf/memory.md).

   The result lines and the list are written through Dash (dash_clientside.set_props), so the server's
   callbacks see them exactly as when a callback wrote them. */
(function () {
  "use strict";

  var queue = []; // {file, batch}; one request at a time, in the order dropped
  var busy = false;

  function setProps(type, stage, props) {
    var dc = window.dash_clientside;
    if (dc && dc.set_props) dc.set_props({ type: type, stage: stage }, props);
  }

  function say(stage, text) {
    setProps("stage-doc-msg", stage, { children: text });
  }

  function runId() {
    var el = document.getElementById("research-run");
    return el && el.value ? el.value : "";
  }

  function post(url, form, onProgress) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.responseType = "json";
      if (onProgress && xhr.upload) xhr.upload.onprogress = onProgress;
      xhr.onload = function () {
        if (xhr.response && typeof xhr.response === "object") resolve(xhr.response);
        else reject(new Error("the server answered " + xhr.status));
      };
      xhr.onerror = function () { reject(new Error("the server could not be reached")); };
      xhr.send(form);
    });
  }

  function progress(item, phase) {
    var b = item.batch;
    var where = b.total > 1 ? "File " + (b.done + 1) + " of " + b.total + ": " : "";
    var read = b.lines.length ? b.lines.join(" ") + " " : "";
    say(b.stage, read + where + phase + " " + item.file.name + "…");
  }

  // The last file of a drop: ask which stages to re-run, show every file's line, redraw the list.
  function finish(b) {
    var form = new FormData();
    form.append("run", b.run);
    form.append("added", b.added ? "1" : "0");
    return post(b.url + "/finish", form).then(
      function (r) { return r.tail || ""; },
      function () { return ""; }
    ).then(function (tail) {
      say(b.stage, b.lines.join(" ") + tail);
      setProps("stage-doc-tick", b.stage, { data: Date.now() });
    });
  }

  function next() {
    var item = queue.shift();
    if (!item) {
      busy = false;
      return;
    }
    var b = item.batch;
    var form = new FormData();
    form.append("run", b.run);
    form.append("stage", String(b.stage));
    form.append("file", item.file, item.file.name);
    progress(item, "sending");
    post(b.url, form, function (e) {
      if (e.lengthComputable && e.loaded >= e.total) progress(item, "reading");
    }).then(
      function (r) {
        b.lines.push(r.line || "");
        b.added = b.added || !!r.added;
      },
      function (err) {
        b.lines.push(item.file.name + ": could not upload it (" + err.message + ").");
      }
    ).then(function () {
      b.done += 1;
      return b.done >= b.total ? finish(b) : null;
    }).then(next);
  }

  var open = null; // the batch still being added to: more files dropped on the same box join it

  function add(box, files) {
    if (!files || !files.length) return;
    var stage = parseInt(box.getAttribute("data-stage"), 10);
    var run = runId();
    if (!run) {
      say(stage, "Pick a research run first: documents are stored per run.");
      return;
    }
    var b = open;
    if (!b || b.stage !== stage || b.run !== run || b.done >= b.total) {
      b = open = { stage: stage, run: run, url: box.getAttribute("data-url"), lines: [], added: false, total: 0, done: 0 };
    }
    b.total += files.length;
    for (var i = 0; i < files.length; i++) queue.push({ file: files[i], batch: b });
    if (!busy) {
      busy = true;
      next();
    }
  }

  function boxOf(target) {
    return target && target.closest ? target.closest(".erw-doc-drop") : null;
  }

  // The file picker is made here, outside the page Dash draws, and thrown away after one use.
  function pick(box) {
    var input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = box.getAttribute("data-accept") || "";
    input.addEventListener("change", function () {
      add(box, Array.prototype.slice.call(input.files || []));
    });
    input.click();
  }

  document.addEventListener("click", function (e) {
    var box = boxOf(e.target);
    if (box) pick(box);
  });

  document.addEventListener("keydown", function (e) {
    var box = boxOf(e.target);
    if (!box || (e.key !== "Enter" && e.key !== " ")) return;
    e.preventDefault();
    pick(box);
  });

  ["dragenter", "dragover"].forEach(function (name) {
    document.addEventListener(name, function (e) {
      var box = boxOf(e.target);
      if (!box) return;
      e.preventDefault();
      box.classList.add("erw-drop--over");
    });
  });

  document.addEventListener("dragleave", function (e) {
    var box = boxOf(e.target);
    if (box && !box.contains(e.relatedTarget)) box.classList.remove("erw-drop--over");
  });

  document.addEventListener("drop", function (e) {
    var box = boxOf(e.target);
    if (!box) return;
    e.preventDefault();
    box.classList.remove("erw-drop--over");
    add(box, Array.prototype.slice.call((e.dataTransfer && e.dataTransfer.files) || []));
  });
})();
