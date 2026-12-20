/* Shared by every page: an htmx request that the server refuses or fails, or that cannot reach
   the server, shows its message in the bar under the top bar instead of changing nothing.
   The server marks such replies with the X-Etal-Error header and sends the message as text. */
(function () {
  "use strict";
  let unreachable = false;

  function show(text) {
    const bar = document.getElementById("request-error");
    bar.querySelector("span").textContent = text;
    bar.hidden = false;
  }

  function hide() {
    document.getElementById("request-error").hidden = true;
  }

  document.addEventListener("htmx:beforeSwap", function (event) {
    const xhr = event.detail.xhr;
    const marked = xhr.getResponseHeader("X-Etal-Error");
    if (!marked && !event.detail.isError) return;
    event.detail.shouldSwap = false;
    show(marked ? xhr.responseText : "The server answered " + xhr.status + " " + xhr.statusText + ".");
  });

  document.addEventListener("htmx:sendError", function () {
    unreachable = true;
    show("The server cannot be reached. Is it still running?");
  });

  document.addEventListener("htmx:afterRequest", function (event) {
    if (unreachable && event.detail.successful) {
      unreachable = false;
      hide();
    }
  });

  document.addEventListener("click", function (event) {
    if (event.target.closest("#request-error button")) hide();
  });
})();
