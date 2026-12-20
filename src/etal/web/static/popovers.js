/* Popovers of every page, in the browser's top layer so no table, scrolling box or window
   edge clips them: the tooltips of the question mark icons (`.tip`, made by `ui.tip`) and the
   citation popovers of the Reports list (`.cite-anchor`). Each popover directly follows its
   anchor. A mouse opens one by hovering the anchor and keeps it open while over the anchor or
   the popover; keyboard focus opens it too. A tap opens it; a second tap closes a tooltip and
   follows a citation count's link. */

(function () {
  var MARGIN = 8;
  var GAP = 4;
  var openPop = null;
  var hideTimer = 0;

  function anchorOf(pop) {
    return pop.previousElementSibling;
  }

  function anchorAt(node) {
    return node instanceof Element ? node.closest(".tip, .cite-anchor") : null;
  }

  function inOpenPop(node) {
    return openPop !== null && node instanceof Node && (openPop.contains(node) || anchorOf(openPop).contains(node));
  }

  function setOpen(anchor, open) {
    anchor.classList.toggle("is-open", open);
    if (anchor.hasAttribute("aria-expanded")) {
      anchor.setAttribute("aria-expanded", String(open));
    }
  }

  function keepOpen() {
    clearTimeout(hideTimer);
    hideTimer = 0;
  }

  function hideSoon() {
    if (!hideTimer) {
      hideTimer = setTimeout(hidePop, 250);
    }
  }

  function hidePop() {
    keepOpen();
    if (!openPop) {
      return;
    }
    if (openPop.matches(":popover-open")) {
      openPop.hidePopover();
    }
    setOpen(anchorOf(openPop), false);
    openPop = null;
  }

  /* Below the anchor, or above it when there is more room there; always inside the window. */
  function placePop(pop, anchor) {
    var box = anchor.getBoundingClientRect();
    pop.style.maxHeight = "";
    var below = innerHeight - box.bottom - GAP - MARGIN;
    var above = box.top - GAP - MARGIN;
    var flip = pop.offsetHeight > below && above > below;
    var room = Math.max(flip ? above : below, 0);
    var height = Math.min(pop.offsetHeight, room);
    pop.style.maxHeight = room + "px";
    pop.style.top = (flip ? box.top - GAP - height : box.bottom + GAP) + "px";
    pop.style.left = Math.max(MARGIN, Math.min(box.left, innerWidth - pop.offsetWidth - MARGIN)) + "px";
  }

  function showPop(anchor) {
    var pop = anchor.nextElementSibling;
    keepOpen();
    if (pop === openPop) {
      return;
    }
    hidePop();
    pop.showPopover();
    setOpen(anchor, true);
    placePop(pop, anchor);
    openPop = pop;
  }

  document.addEventListener("pointerover", function (event) {
    if (event.pointerType !== "mouse") {
      return;
    }
    var anchor = anchorAt(event.target);
    if (anchor) {
      showPop(anchor);
    } else if (inOpenPop(event.target)) {
      keepOpen();
    } else if (openPop && anchorOf(openPop) !== document.activeElement) {
      /* The pointer is elsewhere, also when it never left a copy that htmx swapped in. */
      hideSoon();
    }
  });

  /* Also when the pointer leaves the window from an anchor or its popover. */
  document.addEventListener("pointerout", function (event) {
    if (event.pointerType === "mouse" && inOpenPop(event.target) && !inOpenPop(event.relatedTarget)) {
      hideSoon();
    }
  });

  document.addEventListener("focusin", function (event) {
    var anchor = anchorAt(event.target);
    if (anchor) {
      showPop(anchor);
    }
  });

  document.addEventListener("focusout", function (event) {
    if (inOpenPop(event.target) && !inOpenPop(event.relatedTarget)) {
      hidePop();
    }
  });

  /* The anchor pressed while its popover was closed, and whether by touch or pen. A tap
     focuses the anchor, which opens the popover before the click arrives. */
  var pressedClosed = null;
  var pressedByTouch = false;

  document.addEventListener("pointerdown", function (event) {
    var anchor = anchorAt(event.target);
    pressedClosed = anchor && anchor.nextElementSibling !== openPop ? anchor : null;
    pressedByTouch = event.pointerType !== "mouse";
    if (openPop && !inOpenPop(event.target)) {
      hidePop();
    }
  });

  document.addEventListener("click", function (event) {
    var anchor = anchorAt(event.target);
    var tipText = event.target instanceof Element && event.target.closest(".tip-text");
    /* A tooltip neither sorts its column header, nor toggles the label or summary it sits in. */
    if (tipText || (anchor && anchor.matches(".tip"))) {
      event.preventDefault();
    }
    if (anchor) {
      var wasOpen = anchor !== pressedClosed && anchor.nextElementSibling === openPop;
      if (!wasOpen) {
        event.preventDefault();
        showPop(anchor);
      } else if (anchor.matches(".tip") && pressedByTouch) {
        hidePop();
      }
    }
    pressedClosed = null;
    pressedByTouch = false;
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && openPop) {
      /* Focus inside the popover goes back to its anchor, which must not reopen it. */
      var anchor = openPop.contains(document.activeElement) ? anchorOf(openPop) : null;
      if (anchor) {
        anchor.focus({ preventScroll: true });
      }
      hidePop();
    }
  });

  /* A popover is fixed in the window: it follows its anchor, and closes once that is out of view. */
  function followAnchor(event) {
    if (!openPop || (event.target instanceof Node && openPop.contains(event.target))) {
      return;
    }
    var anchor = anchorOf(openPop);
    var box = anchor.getBoundingClientRect();
    if (box.bottom > 0 && box.top < innerHeight) {
      placePop(openPop, anchor);
    } else {
      hidePop();
    }
  }
  document.addEventListener("scroll", followAnchor, true);
  window.addEventListener("resize", followAnchor);

  /* A refresh by htmx replaces an open popover with a copy, and resets the class and style of
     the copies of elements with an id once settled. The copy opens in place again if the
     pointer or the focus is still on its anchor (which htmx focuses again by its id). */
  document.addEventListener("htmx:afterSettle", function () {
    if (!openPop) {
      return;
    }
    if (!openPop.isConnected) {
      var pop = openPop.id ? document.getElementById(openPop.id) : null;
      openPop = null;
      var anchor = pop ? anchorOf(pop) : null;
      if (anchor && (anchor.matches(":hover") || anchor === document.activeElement)) {
        showPop(anchor);
      }
    } else {
      setOpen(anchorOf(openPop), true);
      placePop(openPop, anchorOf(openPop));
    }
  });
})();
