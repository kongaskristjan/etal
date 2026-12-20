/* Agents page behaviour: a session log reaches the bottom of the window, follows its tail
   unless the reader has scrolled up, and stays where it is when earlier lines are loaded
   above. htmx fetches the lines. */

(function () {
  var SLACK = 40;
  var MARGIN = 16;

  /* Let a log reach the bottom of the window, so its tail is in view without scrolling the
     page. The style sheet's own limit applies where that would leave too little of it. */
  function fit() {
    document.querySelectorAll(".log-lines").forEach(function (box) {
      var top = box.getBoundingClientRect().top + window.scrollY;
      box.style.maxHeight = "max(22rem, " + Math.floor(window.innerHeight - top - MARGIN) + "px)";
    });
  }

  window.addEventListener("resize", fit);
  document.addEventListener("htmx:afterSettle", function (event) {
    if (event.target.id === "agent-facts") {
      fit();
    }
  });
  fit();

  function atEnd(box) {
    return box.scrollHeight - box.scrollTop - box.clientHeight < SLACK;
  }

  document.querySelectorAll(".log-lines").forEach(function (box) {
    var panel = box.parentElement;
    var latest = panel.querySelector(".log-latest");
    var follow = true;
    var fromEnd = null;

    function toEnd() {
      box.scrollTop = box.scrollHeight;
    }

    box.addEventListener("scroll", function () {
      follow = atEnd(box);
      latest.hidden = follow;
    });

    /* Earlier lines are put above the view; remember how far it is from the end. */
    box.addEventListener("htmx:beforeSwap", function (event) {
      var earlier = event.detail.target.classList.contains("log-earlier");
      fromEnd = earlier ? box.scrollHeight - box.scrollTop : null;
    });

    new MutationObserver(function () {
      if (fromEnd !== null) {
        box.scrollTop = box.scrollHeight - fromEnd;
        fromEnd = null;
      } else if (follow) {
        toEnd();
      }
    }).observe(box, { childList: true });

    /* The box changes size with the window, and when its panel is opened. */
    new ResizeObserver(function () {
      if (follow) {
        toEnd();
      }
    }).observe(box);

    latest.addEventListener("click", toEnd);
  });
})();
