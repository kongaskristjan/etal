/* Reports page behaviour: math rendering, abstract rows, figure zoom, tidy filter URLs. */

/* Render the TeX source of every .math element with KaTeX, on load and after each htmx swap. */
htmx.onLoad(function (root) {
  root.querySelectorAll(".math").forEach(function (el) {
    if (el.dataset.tex === undefined) {
      el.dataset.tex = el.textContent;
    }
    katex.render(el.dataset.tex, el, {
      displayMode: el.classList.contains("display"),
      throwOnError: false,
    });
  });
});

document.addEventListener("click", function (event) {
  /* A click on a list row, outside its links and controls, shows or hides its abstract. */
  var row = event.target.closest("tr.report-row");
  if (row && !event.target.closest("a, select, form") && !String(getSelection())) {
    var abstract = row.nextElementSibling;
    abstract.hidden = !abstract.hidden;
    row.querySelector(".abstract-toggle").setAttribute("aria-expanded", String(!abstract.hidden));
  }
  /* A click on a figure opens it at full size. */
  var image = event.target.closest(".report-body img");
  if (image && !image.closest("a")) {
    window.open(image.src, "_blank", "noopener");
  }
});

/* Keep empty filters out of the URL that htmx requests and pushes. */
document.addEventListener("htmx:configRequest", function (event) {
  var data = event.detail.formData;
  if (event.detail.verb !== "get" || !data) {
    return;
  }
  Array.from(data.keys()).forEach(function (name) {
    if (data.get(name) === "") {
      data.delete(name);
    }
  });
});
