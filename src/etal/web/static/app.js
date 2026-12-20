/* Shared by every page: an htmx request that the server refuses or fails, or that cannot reach
   the server, shows its message in the bar under the top bar instead of changing nothing.
   The server marks such replies with the X-Etal-Error header and sends the message as text. */
(function () {
  "use strict";
  let unreachable = false;
  const startDialog = document.getElementById("start-confirmation");

  function show(text) {
    if (startDialog.open) {
      const error = startDialog.querySelector("#start-error");
      error.textContent = text;
      error.hidden = false;
      return;
    }
    const bar = document.getElementById("request-error");
    bar.querySelector("span").textContent = text;
    bar.hidden = false;
  }

  function hide() {
    document.getElementById("request-error").hidden = true;
    const error = startDialog.querySelector("#start-error");
    if (error) error.hidden = true;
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

  document.addEventListener("htmx:afterSwap", function (event) {
    if (event.detail.target !== startDialog) return;
    if (startDialog.querySelector("#start-title")) {
      if (!startDialog.open) startDialog.showModal();
      startDialog.querySelector("#start-title").focus({preventScroll: true});
      startDialog.scrollTop = 0;
    } else if (startDialog.open) {
      startDialog.close();
      document.querySelector("#swarm form button")?.focus();
    }
  });

  startDialog.addEventListener("cancel", function (event) {
    if (startDialog.querySelector("form.htmx-request")) event.preventDefault();
  });

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-cancel-start], [data-close-start]")) startDialog.close();
    if (event.target.closest("#request-error button")) hide();
  });
})();
