/* Select a browser folder or a path on the server for seed import. */
(function () {
  const form = document.getElementById("seed-form");
  const folder = document.getElementById("seed-folder");
  const browse = document.getElementById("seed-browse");
  const path = document.getElementById("path");
  const summary = document.getElementById("seed-folder-summary");
  const error = document.getElementById("seed-folder-error");
  const submit = form.querySelector('button[type="submit"]');
  const maxBytes = Number(form.dataset.maxBytes);
  const maxFiles = Number(form.dataset.maxFiles);

  function uploading() {
    return form.elements.source.value === "upload";
  }

  function folderProblem() {
    const files = Array.from(folder.files);
    if (!files.length) return "Choose a folder containing report.md.";
    if (files.some(file => file.webkitRelativePath.split("/").some(part => part.toLowerCase() === ".etal"))) {
      return "This folder contains .etal data. Choose a dedicated report folder.";
    }
    if (!files.some(file => file.webkitRelativePath.split("/").length === 2 && file.name === "report.md")) {
      return "The selected folder has no report.md at its top level.";
    }
    if (files.length > maxFiles) return `Choose a folder with at most ${maxFiles} files.`;
    if (files.reduce((total, file) => total + file.size, 0) > maxBytes) {
      return `The folder exceeds the report size limit of ${maxBytes / 1048576} MB.`;
    }
    return "";
  }

  function validateFolder(showError) {
    const count = folder.files.length;
    const root = count ? folder.files[0].webkitRelativePath.split("/")[0] : "";
    summary.textContent = count ? `${root} · ${count} ${count === 1 ? "file" : "files"}` : "No folder selected.";
    const problem = folderProblem();
    error.textContent = problem;
    error.hidden = !problem || !showError;
    browse.setAttribute("aria-invalid", String(Boolean(problem && showError)));
    submit.disabled = Boolean(problem);
    return !problem;
  }

  function switchSource() {
    const upload = uploading();
    const supported = "webkitdirectory" in folder;
    document.getElementById("seed-upload-fields").hidden = !upload;
    document.getElementById("seed-server-fields").hidden = upload;
    folder.disabled = !upload || !supported;
    browse.disabled = folder.disabled;
    path.disabled = upload;
    path.required = !upload;
    form.action = upload ? "/reports/seed/upload" : "/reports/seed";
    form.enctype = upload ? "multipart/form-data" : "application/x-www-form-urlencoded";
    submit.disabled = false;
    if (upload) {
      validateFolder(Boolean(folder.files.length));
      if (!supported) {
        error.textContent = "This browser cannot choose folders. Use a server path or a browser with folder selection support.";
        error.hidden = false;
      }
    }
  }

  for (const choice of form.querySelectorAll(".seed-source-choice")) choice.hidden = false;
  for (const radio of form.querySelectorAll('input[name="source"]')) {
    radio.addEventListener("change", switchSource);
  }
  browse.addEventListener("click", () => folder.click());
  folder.addEventListener("change", () => validateFolder(true));
  form.addEventListener("submit", event => {
    if (uploading()) {
      if (!validateFolder(true)) {
        event.preventDefault();
        return;
      }
      submit.textContent = "Uploading…";
    }
    submit.disabled = true;
  });
  form.addEventListener("formdata", event => {
    if (!uploading()) return;
    event.formData.delete("files");
    if (!folderProblem()) {
      for (const file of folder.files) {
        event.formData.append("files", file, file.webkitRelativePath);
      }
    }
  });
  window.addEventListener("pageshow", () => {
    submit.textContent = "Add seed report";
    switchSource();
  });
  switchSource();
})();
