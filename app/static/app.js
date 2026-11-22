// StockWise: small page enhancements. Every page works without this script.
(function () {
  "use strict";

  // Shelf scan: show the chosen photo, allow drag and drop, and show a spinner while scanning.
  var input = document.getElementById("photo");
  var zone = document.getElementById("dropzone");
  var preview = document.getElementById("preview");
  var fileName = document.getElementById("file-name");
  var form = document.getElementById("scan-form");
  var button = document.getElementById("scan-button");
  if (!input || !zone) {
    return;
  }

  function showFile(file) {
    if (!file) {
      return;
    }
    fileName.textContent = file.name;
    if (file.type === "image/jpeg" || file.type === "image/png") {
      preview.src = URL.createObjectURL(file);
      preview.hidden = false;
    }
  }

  input.addEventListener("change", function () {
    showFile(input.files[0]);
  });
  ["dragenter", "dragover"].forEach(function (name) {
    zone.addEventListener(name, function () { zone.classList.add("drag"); });
  });
  ["dragleave", "drop"].forEach(function (name) {
    zone.addEventListener(name, function () { zone.classList.remove("drag"); });
  });
  form.addEventListener("submit", function () {
    button.classList.add("busy");
    button.setAttribute("aria-busy", "true");
  });
}());
