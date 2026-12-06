const tabs = [...document.querySelectorAll(".tool-tab")];
const panel = document.querySelector("#tool-panel");
const fileInput = document.querySelector("#image-file");
const uploadBox = document.querySelector("#upload-box");
const previewRow = document.querySelector("#preview-row");
const previewImage = document.querySelector("#preview-image");
const convertButton = document.querySelector("#convert-button");
const formatOptions = document.querySelector("#format-options");
const resizeOptions = document.querySelector("#resize-options");
const outlineOptions = document.querySelector("#outline-options");
const formatNote = document.querySelector("#format-note");
const statusMessage = document.querySelector("#status-message");

const toolContent = {
  format: {
    kicker: "IMAGE CONVERTER",
    title: "Convert format",
    description: "Change your image into a format that fits your workflow.",
    accept: "image/*",
    hint: "PNG, JPEG, WebP, GIF, or TIFF · up to 20 MB",
    note: "Transparent pixels are preserved when exporting to PNG or WebP.",
    button: "Convert image",
  },
  resize: {
    kicker: "IMAGE RESIZER",
    title: "Resize image",
    description: "Fit an image within new dimensions while keeping its proportions.",
    accept: "image/*",
    hint: "PNG, JPEG, WebP, GIF, or TIFF · up to 20 MB",
    note: "Choose an output format. JPEG exports use a white background.",
    button: "Resize image",
  },
  svg: {
    kicker: "VECTOR TRACER",
    title: "Transparent PNG to SVG",
    description: "Trace transparent PNG artwork into editable vector shapes.",
    accept: ".png,image/png",
    hint: "Transparent PNG only · up to 20 MB · best for logos and illustrations",
    note: "The result is a traced vector—not an SVG wrapper around the original PNG.",
    button: "Create SVG",
  },
  outline: {
    kicker: "DASHED OUTLINE",
    title: "Create dashed outline",
    description: "Follow your artwork's outer and inner edges with a rounded dashed stroke.",
    accept: ".png,.svg,image/png,image/svg+xml",
    hint: "Transparent PNG or vector SVG · up to 20 MB",
    note: "Downloads an editable SVG with a transparent background.",
    button: "Create outline",
  },
};

let operation = "format";
let selectedFile = null;
let previewUrl = null;

function setOperation(nextOperation) {
  operation = nextOperation;
  const content = toolContent[operation];
  tabs.forEach((tab) => {
    const active = tab.dataset.operation === operation;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  });
  panel.setAttribute("aria-labelledby", `tab-${operation}`);
  document.querySelector("#tool-kicker").textContent = content.kicker;
  document.querySelector("#tool-title").textContent = content.title;
  document.querySelector("#tool-description").textContent = content.description;
  document.querySelector("#upload-hint").textContent = content.hint;
  document.querySelector("#button-label").textContent = content.button;
  fileInput.accept = content.accept;
  formatOptions.hidden = operation === "svg" || operation === "outline";
  resizeOptions.hidden = operation !== "resize";
  outlineOptions.hidden = operation !== "outline";
  formatNote.textContent = content.note;
  statusMessage.textContent = "";
  statusMessage.classList.remove("success");
  if (selectedFile && !isSupportedFile(selectedFile, operation)) {
    clearFile();
  }
}

function isSupportedFile(file, tool) {
  const extension = file.name.split(".").pop().toLowerCase();
  if (tool === "svg") return extension === "png" && (!file.type || file.type === "image/png");
  if (tool === "outline") return ["png", "svg"].includes(extension);
  return file.type.startsWith("image/") || ["png", "jpg", "jpeg", "webp", "gif", "tif", "tiff"].includes(extension);
}

function setFile(file) {
  if (!file) return;
  clearFile();
  if (!isSupportedFile(file, operation)) {
    statusMessage.textContent = operation === "svg"
      ? "PNG to SVG needs a PNG file."
      : operation === "outline"
        ? "Choose a transparent PNG or SVG file."
        : "Choose a supported image file.";
    return;
  }
  if (file.size > 20 * 1024 * 1024) {
    statusMessage.textContent = "Choose a file smaller than 20 MB.";
    return;
  }
  selectedFile = file;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(file);
  const isSvgFile = file.name.toLowerCase().endsWith(".svg");
  previewImage.hidden = isSvgFile;
  if (isSvgFile) previewImage.removeAttribute("src");
  else previewImage.src = previewUrl;
  document.querySelector("#file-name").textContent = file.name;
  document.querySelector("#file-size").textContent = `${(file.size / 1024).toFixed(0)} KB`;
  previewRow.hidden = false;
  document.querySelector("#upload-main").textContent = "Choose a different image";
  convertButton.disabled = false;
  statusMessage.textContent = "";
}

function clearFile() {
  selectedFile = null;
  fileInput.value = "";
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  previewImage.hidden = false;
  previewImage.removeAttribute("src");
  previewRow.hidden = true;
  document.querySelector("#upload-main").innerHTML = 'Drop an image here or <u>browse files</u>';
  convertButton.disabled = true;
}

tabs.forEach((tab) => tab.addEventListener("click", () => setOperation(tab.dataset.operation)));
fileInput.addEventListener("change", () => setFile(fileInput.files[0]));
document.querySelector("#remove-file").addEventListener("click", clearFile);
uploadBox.addEventListener("dragover", (event) => {
  event.preventDefault();
  uploadBox.classList.add("dragging");
});
uploadBox.addEventListener("dragleave", () => uploadBox.classList.remove("dragging"));
uploadBox.addEventListener("drop", (event) => {
  event.preventDefault();
  uploadBox.classList.remove("dragging");
  setFile(event.dataTransfer.files[0]);
});

convertButton.addEventListener("click", async () => {
  if (!selectedFile) return;
  const formData = new FormData();
  formData.append("image", selectedFile);
  formData.append("operation", operation === "outline" ? "dashed_outline" : operation);
  if (operation !== "svg" && operation !== "outline") formData.append("format", document.querySelector("#format-select").value);
  if (operation === "resize") {
    formData.append("width", document.querySelector("#width-input").value);
    formData.append("height", document.querySelector("#height-input").value);
  }
  if (operation === "outline") {
    formData.append("dash_length", document.querySelector("#dash-length").value);
    formData.append("dash_gap", document.querySelector("#dash-gap").value);
    formData.append("stroke_width", document.querySelector("#stroke-width").value);
    formData.append("color", document.querySelector("#stroke-color").value);
  }

  convertButton.disabled = true;
  document.querySelector("#button-label").textContent = "Working…";
  statusMessage.classList.remove("success");
  statusMessage.textContent = "Processing your image on the server…";
  try {
    const response = await fetch("/api/convert", { method: "POST", body: formData });
    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || "Conversion failed. Please try again.");
    }
    const blob = await response.blob();
    const downloadUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = downloadUrl;
    const extension = operation === "svg" || operation === "outline"
      ? "svg"
      : document.querySelector("#format-select").value;
    link.download = `${selectedFile.name.replace(/\.[^.]+$/, "")}${operation === "outline" ? "-dashed-outline" : ""}.${extension}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(downloadUrl), 1000);
    statusMessage.textContent = "Done — your download is ready.";
    statusMessage.classList.add("success");
  } catch (error) {
    statusMessage.textContent = error.message || "Something went wrong. Please try again.";
  } finally {
    convertButton.disabled = !selectedFile;
    document.querySelector("#button-label").textContent = toolContent[operation].button;
  }
});
