/* Copy the starter report exactly as shown, with selection as a fallback. */

var seedCopy = document.getElementById("seed-copy");
var seedMarkdown = document.getElementById("seed-markdown");
var seedCopyStatus = document.getElementById("seed-copy-status");

seedCopy.hidden = false;
seedCopy.addEventListener("click", async function () {
  try {
    await navigator.clipboard.writeText(seedMarkdown.textContent);
    seedCopyStatus.textContent = "Copied";
  } catch {
    var range = document.createRange();
    range.selectNodeContents(seedMarkdown);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    seedCopyStatus.textContent = "Selected. Use your device’s Copy command.";
    if (document.execCommand?.("copy")) {
      selection.removeAllRanges();
      seedCopyStatus.textContent = "Copied";
    }
  }
});
