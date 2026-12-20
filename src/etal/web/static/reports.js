/* Reports page behaviour: math rendering, abstract rows, figure zoom. The citation popovers
   are opened by popovers.js. */

/* The abstracts unfolded by a click; they stay unfolded when a filter or sort re-renders the list. */
var unfolded = new Set();

function setFolded(abstract, folded) {
  abstract.hidden = folded;
  var toggle = abstract.previousElementSibling.querySelector(".abstract-toggle");
  toggle.setAttribute("aria-expanded", String(!folded));
}

/* Render the TeX source of every .math element with KaTeX, on load and after each htmx swap. */
htmx.onLoad(function (root) {
  unfolded.forEach(function (id) {
    var abstract = root.querySelector("#" + CSS.escape(id));
    if (abstract) {
      setFolded(abstract, false);
    }
  });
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
  if (row && !event.target.closest("a, select, form, .cite-count") && !String(getSelection())) {
    var abstract = row.nextElementSibling;
    setFolded(abstract, !abstract.hidden);
    if (abstract.hidden) {
      unfolded.delete(abstract.id);
    } else {
      unfolded.add(abstract.id);
    }
  }
  /* A click on a figure opens it at full size. */
  var image = event.target.closest(".report-body img");
  if (image && !image.closest("a")) {
    window.open(image.src, "_blank", "noopener");
  }
});
