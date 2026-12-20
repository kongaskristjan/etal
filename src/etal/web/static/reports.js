/* Reports page behaviour: math rendering, abstract rows, figure zoom, citation popovers. */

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

/* Citation popovers: the reports behind a Cites or Cited by count. A mouse opens one by
   hovering the count and keeps it open while over the count or the popover; keyboard focus
   opens it too; a tap opens it and a second tap follows the count's link. */
var openPop = null;
var hideTimer = 0;
var MARGIN = 8;

function anchorOf(pop) {
  return document.querySelector('[aria-controls="' + pop.id + '"]');
}

function hidePop() {
  clearTimeout(hideTimer);
  if (!openPop) {
    return;
  }
  if (openPop.matches(":popover-open")) {
    openPop.hidePopover();
  }
  var anchor = anchorOf(openPop);
  if (anchor) {
    anchor.setAttribute("aria-expanded", "false");
  }
  openPop = null;
}

/* Below the count, or above it when there is more room there; always inside the window. */
function placePop(pop, anchor) {
  var box = anchor.getBoundingClientRect();
  pop.style.maxHeight = "";
  var below = innerHeight - box.bottom - 4 - MARGIN;
  var above = box.top - 4 - MARGIN;
  var flip = pop.offsetHeight > below && above > below;
  var room = Math.max(flip ? above : below, 0);
  var height = Math.min(pop.offsetHeight, room);
  pop.style.maxHeight = room + "px";
  pop.style.top = (flip ? box.top - 4 - height : box.bottom + 4) + "px";
  pop.style.left = Math.max(MARGIN, Math.min(box.left, innerWidth - pop.offsetWidth - MARGIN)) + "px";
}

function showPop(anchor) {
  var pop = document.getElementById(anchor.getAttribute("aria-controls"));
  clearTimeout(hideTimer);
  if (pop === openPop) {
    return;
  }
  hidePop();
  pop.showPopover();
  anchor.setAttribute("aria-expanded", "true");
  placePop(pop, anchor);
  openPop = pop;
}

function inOpenPop(node) {
  return openPop !== null && node instanceof Node && openPop.parentElement.contains(node);
}

document.addEventListener("pointerover", function (event) {
  if (event.pointerType !== "mouse") {
    return;
  }
  var anchor = event.target.closest(".cite-anchor");
  if (anchor) {
    showPop(anchor);
  } else if (inOpenPop(event.target)) {
    clearTimeout(hideTimer);
  }
});

document.addEventListener("pointerout", function (event) {
  if (event.pointerType === "mouse" && inOpenPop(event.target) && !inOpenPop(event.relatedTarget)) {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(hidePop, 250);
  }
});

document.addEventListener("focusin", function (event) {
  var anchor = event.target.closest(".cite-anchor");
  if (anchor) {
    showPop(anchor);
  }
});

document.addEventListener("focusout", function (event) {
  if (inOpenPop(event.target) && !inOpenPop(event.relatedTarget)) {
    hidePop();
  }
});

/* The count pressed while its popover was closed: a tap focuses it, which opens the popover
   before the click, and that click must not follow the link yet. */
var pressedClosed = null;

document.addEventListener("pointerdown", function (event) {
  var anchor = event.target.closest(".cite-anchor");
  pressedClosed = anchor && anchor.getAttribute("aria-expanded") !== "true" ? anchor : null;
  if (openPop && !inOpenPop(event.target)) {
    hidePop();
  }
});

document.addEventListener("click", function (event) {
  var anchor = event.target.closest(".cite-anchor");
  if (anchor && (anchor === pressedClosed || anchor.getAttribute("aria-expanded") !== "true")) {
    event.preventDefault();
    showPop(anchor);
  }
  pressedClosed = null;
});

document.addEventListener("keydown", function (event) {
  if (event.key === "Escape" && openPop) {
    /* Focus inside the popover goes back to its count, which must not reopen it. */
    var anchor = openPop.contains(document.activeElement) ? anchorOf(openPop) : null;
    if (anchor) {
      anchor.focus({ preventScroll: true });
    }
    hidePop();
  }
});

/* A popover is fixed in the window: it follows its count, and closes once the count is out of view. */
function followAnchor(event) {
  if (!openPop || (event.target instanceof Node && openPop.contains(event.target))) {
    return;
  }
  var anchor = anchorOf(openPop);
  var box = anchor ? anchor.getBoundingClientRect() : null;
  if (box && box.bottom > 0 && box.top < innerHeight) {
    placePop(openPop, anchor);
  } else {
    hidePop();
  }
}
document.addEventListener("scroll", followAnchor, true);
window.addEventListener("resize", followAnchor);
