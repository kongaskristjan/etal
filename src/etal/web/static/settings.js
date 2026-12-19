/* Settings page behaviour: live shares of weights, unit readouts, model rows, unsaved changes. */

(function () {
  var form = document.querySelector("form.settings");
  if (!form) {
    return;
  }

  function weight(input) {
    var value = parseFloat(input.value);
    return isFinite(value) && value > 0 ? value : 0;
  }

  /* Show what share of the total each weight of a group has, as a percentage and as a bar. */
  function updateShares(group) {
    var inputs = Array.from(group.querySelectorAll("[data-weight]"));
    var total = inputs.reduce(function (sum, input) { return sum + weight(input); }, 0);
    var segments = group.querySelectorAll("[data-seg]");
    inputs.forEach(function (input, index) {
      var share = total ? weight(input) / total : 0;
      input.closest("label, tr").querySelector("[data-share]").textContent =
        total ? Math.round(share * 1000) / 10 + "%" : "–";
      if (segments[index]) {
        segments[index].style.width = share * 100 + "%";
      }
    });
  }

  function duration(seconds) {
    var left = Math.round(seconds);
    var parts = [];
    [["d", 86400], ["h", 3600], ["min", 60], ["s", 1]].forEach(function (unit) {
      var count = Math.floor(left / unit[1]);
      left -= count * unit[1];
      if (count) {
        parts.push(count + " " + unit[0]);
      }
    });
    return parts.slice(0, 2).join(" ");
  }

  /* Say a quantity in a larger unit where that reads better: seconds as hours, MB as GB. */
  function updateReadout(output) {
    var value = parseFloat(output.closest(".quantity").querySelector("input").value);
    var text = "";
    if (output.dataset.readout === "s" && value >= 60) {
      text = duration(value);
    } else if (output.dataset.readout === "MB" && value >= 1024) {
      text = Math.round(value / 102.4) / 10 + " GB";
    }
    output.textContent = text;
  }

  function addRow(button) {
    var body = button.closest(".control").querySelector("tbody");
    var numbers = Array.from(body.querySelectorAll("select")).map(function (select) {
      return Number(select.name.split(".")[1]);
    });
    var last = body.querySelector("tr:last-child select");
    var template = form.querySelector("[data-row-template]").innerHTML;
    body.insertAdjacentHTML("beforeend", template.replaceAll("__n__", Math.max(-1, ...numbers) + 1));
    var row = body.lastElementChild;
    if (last) {
      row.querySelector("select").value = last.value;
    }
    row.querySelector("input[type=text]").focus();
    updateShares(body.closest("[data-shares]"));
  }

  form.addEventListener("click", function (event) {
    var remove = event.target.closest("[data-remove-row]");
    var add = event.target.closest("[data-add-row]");
    if (remove) {
      var group = remove.closest("[data-shares]");
      remove.closest("tr").remove();
      updateShares(group);
    } else if (add) {
      addRow(add);
    } else {
      return;
    }
    form.dataset.dirty = "";
  });

  form.addEventListener("input", function (event) {
    var group = event.target.closest("[data-shares]");
    var quantity = event.target.closest(".quantity");
    if (group) {
      updateShares(group);
    }
    if (quantity && quantity.querySelector("[data-readout]")) {
      updateReadout(quantity.querySelector("[data-readout]"));
    }
    form.dataset.dirty = "";
  });

  /* Leaving with unsaved changes asks first; saving does not. */
  var saving = false;
  form.addEventListener("submit", function () { saving = true; });
  window.addEventListener("beforeunload", function (event) {
    if ("dirty" in form.dataset && !saving) {
      event.preventDefault();
    }
  });

  /* A link to a field (#goal) also puts the cursor into it. */
  function focusTarget() {
    var field = document.getElementById(location.hash.slice(1));
    if (field && field.matches(".field")) {
      field.querySelector("textarea, input, select").focus();
    }
  }
  window.addEventListener("hashchange", focusTarget);

  form.querySelectorAll("[data-shares]").forEach(updateShares);
  form.querySelectorAll("[data-readout]").forEach(updateReadout);
  focusTarget();
})();
