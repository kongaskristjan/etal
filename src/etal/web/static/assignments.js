/* Assignments page behaviour: the type hints, the report picker (search, chips, abstracts),
   and a list that does not refresh while something in it is unfolded. */

(function () {
  var form = document.getElementById("assign-form");
  if (!form) {
    return;
  }
  var picked = document.getElementById("picked");
  var summary = document.getElementById("pick-summary");
  var search = document.getElementById("pick-search");
  var boxes = Array.from(form.querySelectorAll('input[name="report"]'));

  function type() {
    var checked = form.querySelector('input[name="type"]:checked');
    return checked ? checked.value : "";
  }

  /* Show the chosen type's hint. */
  function update() {
    var kind = type();
    form.querySelectorAll(".type-hint").forEach(function (hint) {
      hint.hidden = hint.dataset.type !== kind;
    });
  }

  /* One removable chip per selected report. */
  function showSelection() {
    var selected = boxes.filter(function (box) { return box.checked; });
    picked.replaceChildren.apply(picked, selected.map(function (box) {
      var chip = document.createElement("button");
      var title = document.createElement("span");
      chip.type = "button";
      chip.title = "Deselect";
      chip.dataset.report = box.value;
      title.textContent = box.closest(".pick").querySelector(".pick-title").textContent;
      chip.append(title);
      return chip;
    }));
    summary.textContent = selected.length ? selected.length + " selected" : "";
  }

  function filter() {
    var terms = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    boxes.forEach(function (box) {
      var item = box.closest(".pick");
      var match = terms.every(function (term) { return item.dataset.search.includes(term); });
      item.hidden = !match;
      shown += match;
    });
    document.getElementById("pick-none").hidden = shown > 0;
  }

  form.addEventListener("change", function (event) {
    if (event.target.name === "report") {
      showSelection();
    } else {
      update();
    }
  });

  form.addEventListener("click", function (event) {
    var chip = event.target.closest(".picked button");
    if (chip) {
      boxes.find(function (box) { return box.value === chip.dataset.report; }).checked = false;
      showSelection();
    }
    var toggle = event.target.closest(".abstract-toggle");
    if (toggle) {
      var abstract = document.getElementById(toggle.getAttribute("aria-controls"));
      abstract.hidden = !abstract.hidden;
      toggle.setAttribute("aria-expanded", String(!abstract.hidden));
      renderMath(abstract);
      /* Links open in a new tab, so the form keeps what was entered. */
      abstract.querySelectorAll("a[href]").forEach(function (link) {
        link.target = "_blank";
        link.rel = "noopener";
      });
    }
  });

  if (search) {
    search.addEventListener("input", filter);
    /* Enter in the search box filters; it must not submit the form. */
    search.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
      }
    });
  }

  function renderMath(root) {
    root.querySelectorAll(".math:not([data-tex])").forEach(function (el) {
      el.dataset.tex = el.textContent;
      katex.render(el.dataset.tex, el, {
        displayMode: el.classList.contains("display"),
        throwOnError: false,
      });
    });
  }

  /* A poll of the list would fold up a change form being filled in, or the earlier agents. */
  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var list = event.detail.elt;
    if (list.id === "assignment-list" && list.querySelector("details[open]")) {
      event.preventDefault();
    }
  });

  update();
  showSelection();
})();
