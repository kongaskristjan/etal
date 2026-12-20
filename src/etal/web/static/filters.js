/* Shared by pages with a filter form: keep empty filters out of the URL that htmx requests
   and pushes. */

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
