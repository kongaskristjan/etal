/* Copy the seed report instructions exactly as shown, with selection as a fallback. */

var seedCopy = document.getElementById("seed-copy");
var seedInstructions = document.getElementById("seed-instructions");
var seedCopyStatus = document.getElementById("seed-copy-status");

seedCopy.hidden = false;
seedCopy.addEventListener("click", async function () {
  try {
    await navigator.clipboard.writeText(seedInstructions.textContent);
    seedCopyStatus.textContent = "Copied";
  } catch {
    var range = document.createRange();
    range.selectNodeContents(seedInstructions);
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
