/* Settings page behaviour: live shares of weights, unit readouts, model rows and the models
   offered per harness, agent type cards and the fallback type's choices, unsaved changes. */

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
      input.closest(".type-weight, .model-row").querySelector("[data-share]").textContent =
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

  var HARNESS = "select[name$='.harness']";
  var harnessModels = JSON.parse(form.dataset.models);
  var effortLevels = JSON.parse(form.dataset.efforts);
  /* Keep each row's last choices per harness, including effort and sub-agent defaults. */
  var earlier = new WeakMap();

  function updateEfforts(row, saved) {
    var catalog = effortLevels[row.dataset.harness] || {};
    var fields = row.querySelectorAll(".model-pick input");
    row.querySelectorAll("[data-effort]").forEach(function (select, index) {
      var model = fields[index].value.trim() || fields[0].value.trim();
      var levels = Object.hasOwn(catalog, model) ? catalog[model] : catalog[""] || [];
      var value = saved ? saved[index] : select.value;
      select.replaceChildren(new Option("Default", ""), ...levels.map(level => new Option(level)));
      select.value = levels.includes(value) ? value : "";
    });
  }

  function switchHarness(harnessSelect) {
    var row = harnessSelect.closest(".model-row");
    var harness = harnessSelect.value;
    var names = harnessModels[harness] || [];
    var remembered = earlier.get(row) || new Map();
    remembered.set(row.dataset.harness, {
      models: Array.from(row.querySelectorAll(".model-pick input"), input => input.value),
      efforts: Array.from(row.querySelectorAll("[data-effort]"), select => select.value)
    });
    earlier.set(row, remembered);
    row.dataset.harness = harness;
    var saved = remembered.get(harness) || {models: [names[0] || "", ""], efforts: []};
    row.querySelectorAll("[data-real]").forEach(field => field.hidden = harness === "fake");
    row.querySelectorAll("[data-model-select]").forEach(function (select, index) {
      var input = select.nextElementSibling;
      var child = select.hasAttribute("data-child");
      input.value = saved.models[index];
      select.replaceChildren(...names.map(name => new Option(name)));
      if (child) select.prepend(new Option("Default", ""));
      select.add(new Option("other…", "other"));
      input.hidden = names.includes(input.value) || (child && !input.value);
      select.value = input.hidden ? input.value : "other";
    });
    updateEfforts(row, saved.efforts);
  }

  /* A listed model goes into the model id field; "other…" opens that field for any id. */
  function chooseModel(select) {
    var input = select.nextElementSibling;
    input.hidden = select.value !== "other";
    if (input.hidden) {
      input.value = select.value;
    } else {
      input.focus();
      input.select();
    }
    updateEfforts(select.closest(".model-row"));
  }

  function addRow(button) {
    var body = button.closest(".control").querySelector(".models");
    var numbers = Array.from(body.querySelectorAll(HARNESS)).map(function (select) {
      return Number(select.name.split(".")[1]);
    });
    var last = body.querySelector(".model-row:last-child " + HARNESS);
    var template = form.querySelector("[data-row-template]").innerHTML;
    body.insertAdjacentHTML("beforeend", template.replaceAll("__n__", Math.max(-1, ...numbers) + 1));
    var harness = body.lastElementChild.querySelector(HARNESS);
    if (last) {
      harness.value = last.value;
    }
    switchHarness(harness);
    body.lastElementChild.querySelector("[data-model-select]").focus();
    updateShares(body);
  }

  /* The colour class of a type name, as `type_class` derives it on the server (CRC-32). */
  function typeClass(name) {
    var crc = -1;
    for (var i = 0; i < name.length; i++) {
      crc ^= name.charCodeAt(i);
      for (var bit = 0; bit < 8; bit++) {
        crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
      }
    }
    return "type-c" + ((crc ^ -1) >>> 0) % 9;
  }

  var typeChoice = form.querySelector("[data-type-choice]");

  /* Offer the names of the type cards as fallback types and choose `chosen` (by default the
     current choice); a chosen name that is not listed stays chosen, marked, so saving says
     what to fix. */
  function updateTypeChoice(chosen) {
    if (!typeChoice) {
      return;
    }
    chosen = chosen || typeChoice.value;
    var names = Array.from(form.querySelectorAll("[data-type-name]"))
      .map(function (input) { return input.value.trim().toLowerCase(); })
      .filter(function (name, index, all) { return name && all.indexOf(name) === index; });
    typeChoice.replaceChildren(...names.map(function (name) { return new Option(name); }));
    if (chosen && !names.includes(chosen)) {
      typeChoice.add(new Option(chosen + " (not listed)", chosen));
    }
    typeChoice.value = chosen;
  }

  /* A renamed type keeps its tag colour in step, and stays the fallback type if it was. */
  function renameType(input) {
    var name = input.value.trim().toLowerCase();
    var card = input.closest("[data-type-row]");
    var colour = name ? typeClass(name) : "";
    var tag = card.querySelector("[data-type-tag]");
    tag.textContent = name || "new type";
    tag.className = "tag " + colour;
    card.querySelector("[data-seg]").className = "seg " + colour;
    var follow = name && typeChoice && typeChoice.value === input.dataset.was;
    if (name) {
      input.dataset.was = name;
    }
    updateTypeChoice(follow ? name : "");
  }

  function addType(button) {
    var cards = button.closest(".control").querySelector(".type-cards");
    var numbers = Array.from(cards.querySelectorAll("[data-type-name]")).map(function (input) {
      return Number(input.name.split(".")[1]);
    });
    var template = form.querySelector("[data-type-template]").innerHTML;
    cards.insertAdjacentHTML("beforeend", template.replaceAll("__n__", Math.max(-1, ...numbers) + 1));
    cards.lastElementChild.querySelector("[data-type-name]").focus();
    updateShares(cards);
  }

  form.querySelectorAll("[data-type-name]").forEach(function (input) {
    input.dataset.was = input.value.trim().toLowerCase();
  });

  form.addEventListener("click", function (event) {
    var remove = event.target.closest("[data-remove-row]");
    var add = event.target.closest("[data-add-row]");
    var addTypeButton = event.target.closest("[data-add-type]");
    if (remove) {
      var group = remove.closest("[data-shares]");
      remove.closest(".model-row, [data-type-row]").remove();
      updateShares(group);
      updateTypeChoice();
    } else if (add) {
      addRow(add);
    } else if (addTypeButton) {
      addType(addTypeButton);
    } else {
      return;
    }
    form.dataset.dirty = "";
  });

  /* The warning about missing API keys only applies to API billing. */
  function showBillingWarning(select) {
    var warning = select.closest(".control").querySelector("[data-billing-warning]");
    if (warning) {
      warning.hidden = select.value !== "api";
    }
  }

  form.addEventListener("change", function (event) {
    if (event.target.matches(HARNESS)) {
      switchHarness(event.target);
    } else if (event.target.matches("[data-model-select]")) {
      chooseModel(event.target);
    } else if (event.target.matches("[name='billing']")) {
      showBillingWarning(event.target);
    }
  });

  form.addEventListener("input", function (event) {
    var group = event.target.closest("[data-shares]");
    var quantity = event.target.closest(".quantity");
    if (group) {
      updateShares(group);
    }
    if (event.target.matches("[data-type-name]")) {
      renameType(event.target);
    }
    if (event.target.matches(".model-pick input")) {
      updateEfforts(event.target.closest(".model-row"));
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
