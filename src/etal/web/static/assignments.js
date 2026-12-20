/* Assignments page behaviour: the type switch, the report picker (search, chips, abstracts)
   and a submit button that says what will be queued. */

(function () {
  var form = document.getElementById("assign-form");
  if (!form) {
    return;
  }
  var picker = document.getElementById("picker");
  var picked = document.getElementById("picked");
  var summary = document.getElementById("pick-summary");
  var search = document.getElementById("pick-search");
  var button = document.getElementById("queue-button");
  var boxes = Array.from(form.querySelectorAll('input[name="report"]'));

  function checkedType() {
    return form.querySelector('input[name="type"]:checked');
  }

  /* How many prior reports an agent of the chosen type is given. */
  function subset() {
    var checked = checkedType();
    return checked ? Number(checked.dataset.reports) : 0;
  }

  /* Disable the picker for types without prior reports, show the type's instruction and its
     number of reports, label the button. */
  function update() {
    var checked = checkedType();
    var kind = checked ? checked.value : "";
    picker.disabled = !subset();
    document.getElementById("type-reports").textContent = subset();
    form.querySelectorAll(".type-hint").forEach(function (hint) {
      hint.hidden = hint.dataset.type !== kind;
    });
    var count = parseInt(form.elements.count.value, 10);
    button.textContent = count > 0 && kind
      ? "Queue " + count + " " + kind + " agent" + (count === 1 ? "" : "s")
      : "Queue agents";
  }

  /* One removable chip per selected report, and how many reports are left to sampling. */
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
    var sampled = Math.max(0, subset() - selected.length);
    summary.textContent = !selected.length ? ""
      : selected.length + " selected · " + (sampled
        ? "plus " + sampled + " sampled report" + (sampled === 1 ? "" : "s") + " per agent"
        : "no further reports are sampled");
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
    if (event.target.name !== "report") {
      update();
    }
    showSelection();
  });
  form.elements.count.addEventListener("input", update);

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

  update();
  showSelection();
})();
