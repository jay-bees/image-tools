const tabs = [...document.querySelectorAll(".tool-tab")];
const panel = document.querySelector("#tool-panel");
const fileInput = document.querySelector("#image-file");
const folderInput = document.querySelector("#folder-input");
const uploadBox = document.querySelector("#upload-box");
const previewRow = document.querySelector("#preview-row");
const convertButton = document.querySelector("#convert-button");
const formatOptions = document.querySelector("#format-options");
const resizeOptions = document.querySelector("#resize-options");
const outlineOptions = document.querySelector("#outline-options");
const formatNote = document.querySelector("#format-note");
const statusMessage = document.querySelector("#status-message");

const MAX_FILE_SIZE = 20 * 1024 * 1024;
const MAX_BATCH_SIZE = 200 * 1024 * 1024;
const MAX_BATCH_FILES = 100;
const toolContent = {
  format: {
    kicker: "IMAGE CONVERTER",
    title: "Convert format",
    description: "Change your images into a format that fits your workflow.",
    accept: "image/*",
    hint: "Up to 100 files · 20 MB each · 200 MB per batch",
    note: "Transparent pixels are preserved when exporting to PNG or WebP.",
    button: "Convert images",
  },
  resize: {
    kicker: "IMAGE RESIZER",
    title: "Resize image",
    description: "Fit images within new dimensions while keeping their proportions.",
    accept: "image/*",
    hint: "Up to 100 files · 20 MB each · 200 MB per batch",
    note: "Choose an output format. JPEG exports use a white background.",
    button: "Resize images",
  },
  svg: {
    kicker: "VECTOR TRACER",
    title: "Transparent PNG to SVG",
    description: "Trace transparent PNG artwork into editable vector shapes.",
    accept: ".png,image/png",
    hint: "Transparent PNGs only · up to 100 files · 20 MB each · 200 MB per batch",
    note: "The result is a traced vector—not an SVG wrapper around the original PNG.",
    button: "Create SVGs",
  },
  outline: {
    kicker: "DASHED OUTLINE",
    title: "Create dashed outline",
    description: "Follow your artwork's outer and inner edges with a rounded dashed stroke.",
    accept: ".png,.svg,image/png,image/svg+xml",
    hint: "Transparent PNG or vector SVG · up to 100 files · 20 MB each · 200 MB per batch",
    note: "PNG exports have a transparent background. Batch results download as one ZIP.",
    button: "Create outlines",
  },
};

let operation = "format";
let selectedFiles = [];

function isBatchSelection() {
  return selectedFiles.length > 1 || selectedFiles.some(({ relativePath }) => /[\\/]/.test(relativePath));
}

function isSupportedFile(file, tool) {
  const extension = file.name.split(".").pop().toLowerCase();
  if (tool === "svg") return extension === "png" && (!file.type || file.type === "image/png");
  if (tool === "outline") return ["png", "svg"].includes(extension);
  return ["png", "jpg", "jpeg", "webp", "gif", "tif", "tiff", "bmp"].includes(extension);
}

function updateSelection() {
  const count = selectedFiles.length;
  const totalSize = selectedFiles.reduce((sum, item) => sum + item.file.size, 0);
  const formattedSize = totalSize < 1024
    ? `${totalSize} B`
    : totalSize < 1024 * 1024
      ? `${(totalSize / 1024).toFixed(0)} KB`
      : `${(totalSize / (1024 * 1024)).toFixed(2)} MB`;
  document.querySelector("#file-name").textContent = `${count} ${count === 1 ? "file" : "files"} selected`;
  document.querySelector("#file-size").textContent = `${formattedSize} · folder paths retained in ZIP`;

  const fileList = document.querySelector("#file-list");
  fileList.replaceChildren();
  selectedFiles.forEach(({ file, relativePath }) => {
    const item = document.createElement("li");
    const name = document.createElement("span");
    const size = document.createElement("small");
    name.textContent = relativePath;
    size.textContent = file.size < 1024 ? `${file.size} B` : `${(file.size / 1024).toFixed(0)} KB`;
    item.append(name, size);
    fileList.append(item);
  });

  previewRow.hidden = count === 0;
  convertButton.disabled = count === 0;
  document.querySelector("#button-label").textContent = isBatchSelection()
    ? "Export ZIP"
    : toolContent[operation].button;
  document.querySelector("#upload-main").textContent = count
    ? "Drop more files or folders to add them"
    : "Drop multiple images or folders here";
}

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
  fileInput.accept = content.accept;
  formatOptions.hidden = operation === "svg" || operation === "outline";
  resizeOptions.hidden = operation !== "resize";
  outlineOptions.hidden = operation !== "outline";
  formatNote.textContent = content.note;
  statusMessage.textContent = "";
  statusMessage.classList.remove("success");

  const compatibleFiles = selectedFiles.filter(({ file }) => isSupportedFile(file, operation));
  if (compatibleFiles.length !== selectedFiles.length) {
    selectedFiles = compatibleFiles;
    statusMessage.textContent = "Some selected files were removed because this tool does not support them.";
  }
  updateSelection();
}

function addFiles(items) {
  const knownFiles = new Set(
    selectedFiles.map(({ file, relativePath }) => `${relativePath}:${file.size}:${file.lastModified}`),
  );
  let skipped = 0;
  for (const item of items) {
    const { file, relativePath = file.name } = item;
    const key = `${relativePath}:${file.size}:${file.lastModified}`;
    if (knownFiles.has(key)) continue;
    if (!isSupportedFile(file, operation) || file.size > MAX_FILE_SIZE) {
      skipped += 1;
      continue;
    }
    const totalSize = selectedFiles.reduce((sum, selected) => sum + selected.file.size, 0);
    if (selectedFiles.length >= MAX_BATCH_FILES || totalSize + file.size > MAX_BATCH_SIZE) {
      skipped += 1;
      continue;
    }
    selectedFiles.push({ file, relativePath });
    knownFiles.add(key);
  }
  updateSelection();
  statusMessage.classList.remove("success");
  statusMessage.textContent = skipped
    ? `${skipped} file${skipped === 1 ? "" : "s"} skipped (unsupported, over the size limit, or batch is full).`
    : "";
}

function clearFiles() {
  selectedFiles = [];
  fileInput.value = "";
  folderInput.value = "";
  updateSelection();
  statusMessage.textContent = "";
}

function fileEntryToFile(entry) {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

function readDirectoryEntries(reader) {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function collectEntry(entry, parentPath = "") {
  if (entry.isFile) {
    const file = await fileEntryToFile(entry);
    return [{ file, relativePath: `${parentPath}${file.name}` }];
  }
  if (!entry.isDirectory) return [];

  const directoryPath = `${parentPath}${entry.name}/`;
  const reader = entry.createReader();
  const collected = [];
  while (true) {
    const entries = await readDirectoryEntries(reader);
    if (!entries.length) break;
    const nestedFiles = await Promise.all(entries.map((nested) => collectEntry(nested, directoryPath)));
    collected.push(...nestedFiles.flat());
  }
  return collected;
}

tabs.forEach((tab) => tab.addEventListener("click", () => setOperation(tab.dataset.operation)));
fileInput.addEventListener("change", () => {
  addFiles([...fileInput.files].map((file) => ({ file, relativePath: file.name })));
  fileInput.value = "";
});
folderInput.addEventListener("change", () => {
  addFiles([...folderInput.files].map((file) => ({
    file,
    relativePath: file.webkitRelativePath || file.name,
  })));
  folderInput.value = "";
});
document.querySelector("#browse-files").addEventListener("click", () => fileInput.click());
document.querySelector("#browse-folder").addEventListener("click", () => folderInput.click());
document.querySelector("#remove-file").addEventListener("click", clearFiles);
uploadBox.addEventListener("keydown", (event) => {
  if (event.target === uploadBox && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    fileInput.click();
  }
});
uploadBox.addEventListener("dragover", (event) => {
  event.preventDefault();
  uploadBox.classList.add("dragging");
});
uploadBox.addEventListener("dragleave", (event) => {
  if (!uploadBox.contains(event.relatedTarget)) uploadBox.classList.remove("dragging");
});
uploadBox.addEventListener("drop", async (event) => {
  event.preventDefault();
  uploadBox.classList.remove("dragging");
  try {
    const items = [...event.dataTransfer.items];
    const droppedFiles = [...event.dataTransfer.files];
    if (items.some((item) => typeof item.webkitGetAsEntry === "function")) {
      const entries = items.map((item) => item.webkitGetAsEntry()).filter(Boolean);
      if (entries.length) {
        const files = await Promise.all(entries.map((entry) => collectEntry(entry)));
        addFiles(files.flat());
      } else {
        addFiles(droppedFiles.map((file) => ({ file, relativePath: file.name })));
      }
    } else {
      addFiles(droppedFiles.map((file) => ({ file, relativePath: file.name })));
    }
  } catch {
    statusMessage.textContent = "Could not read the dropped files or folder. Try browsing for it instead.";
  }
});

convertButton.addEventListener("click", async () => {
  if (!selectedFiles.length) return;
  const filesForExport = [...selectedFiles];
  const operationForExport = operation;
  const batch = filesForExport.length > 1 || filesForExport.some(({ relativePath }) => /[\\/]/.test(relativePath));
  const outputFormat = operationForExport === "outline"
    ? document.querySelector("#outline-format").value
    : operationForExport === "svg"
      ? "svg"
      : document.querySelector("#format-select").value;
  const formData = new FormData();
  formData.append("operation", operationForExport === "outline" ? "dashed_outline" : operationForExport);
  filesForExport.forEach(({ file, relativePath }) => {
    formData.append("images", file, file.name);
    formData.append("relative_paths", relativePath);
  });
  if (operationForExport !== "svg" && operationForExport !== "outline") {
    formData.append("format", outputFormat);
  }
  if (operationForExport === "resize") {
    formData.append("width", document.querySelector("#width-input").value);
    formData.append("height", document.querySelector("#height-input").value);
  }
  if (operationForExport === "outline") {
    formData.append("outline_format", outputFormat);
    formData.append("dash_length", document.querySelector("#dash-length").value);
    formData.append("dash_gap", document.querySelector("#dash-gap").value);
    formData.append("stroke_width", document.querySelector("#stroke-width").value);
    formData.append("color", document.querySelector("#stroke-color").value);
  }

  convertButton.disabled = true;
  document.querySelector("#button-label").textContent = "Working…";
  statusMessage.classList.remove("success");
  statusMessage.textContent = `Processing ${filesForExport.length} file${filesForExport.length === 1 ? "" : "s"} on the server…`;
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
    const extension = batch ? "zip" : outputFormat;
    const suffix = operationForExport === "outline" && extension !== "zip" ? "-dashed-outline" : "";
    link.download = batch
      ? "converted-images.zip"
      : `${filesForExport[0].file.name.replace(/\.[^.]+$/, "")}${suffix}.${extension}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(downloadUrl), 1000);
    if (operation === operationForExport) {
      statusMessage.textContent = `Done — ${batch ? "your ZIP download is" : "your download is"} ready.`;
      statusMessage.classList.add("success");
    }
  } catch (error) {
    statusMessage.textContent = error.message || "Something went wrong. Please try again.";
  } finally {
    convertButton.disabled = selectedFiles.length === 0;
    document.querySelector("#button-label").textContent = isBatchSelection()
      ? "Export ZIP"
      : toolContent[operation].button;
  }
});

updateSelection();
