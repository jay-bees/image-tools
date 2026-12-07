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
const outlinePreview = document.querySelector("#outline-preview");
const outlinePreviewImage = document.querySelector("#outline-preview-image");
const outlinePreviewFileLabel = document.querySelector("#outline-preview-file");
const outlinePreviewStatus = document.querySelector("#outline-preview-status");
const formatNote = document.querySelector("#format-note");
const statusMessage = document.querySelector("#status-message");
const artBrowser = document.querySelector("#art-browser");
const artSearchForm = document.querySelector("#art-search-form");
const artQuery = document.querySelector("#art-query");
const artCategory = document.querySelector("#art-category");
const artSearchButton = document.querySelector("#art-search-button");
const artStatus = document.querySelector("#art-status");
const artResults = document.querySelector("#art-results");
const artLoadMore = document.querySelector("#art-load-more");
const backgroundEditor = document.querySelector("#background-editor");
const backgroundCanvas = document.querySelector("#background-canvas");
const restoreBrushSize = document.querySelector("#restore-brush-size");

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
  frame: {
    kicker: "FRAME TV PREP",
    title: "Create Frame TV images",
    description: "Center-crop landscape photos to exact Frame TV dimensions and export as JPG.",
    accept: "image/*",
    hint: "Up to 100 images · 20 MB each · 200 MB per batch",
    note: "Landscape only; center-cropped to 16:9. JPG dimensions use width 16×n and height 9×n, minimum 3472 × 1953. Smaller photos are upscaled; larger ones use the biggest compliant size they support.",
    button: "Create Frame TV JPGs",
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
    description: "Adjust the dashed stroke and preview it before exporting.",
    accept: ".png,.svg,image/png,image/svg+xml",
    hint: "Transparent PNG or vector SVG · up to 100 files · 20 MB each · 200 MB per batch",
    note: "PNG exports have a transparent background. Preview the first file; batch exports use the same settings for every file.",
    button: "Create outlines",
  },
  background: {
    kicker: "BACKGROUND REMOVER",
    title: "Remove image background",
    description: "Create a transparent cutout, then restore any subject details the model misses.",
    accept: ".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp",
    hint: "One JPEG, PNG, or WebP photo · 20 MB maximum",
    note: "The first use downloads the model to the server. It is cached for later use.",
    button: "Remove background",
  },
};

let operation = "format";
let selectedFiles = [];
let backgroundReady = false;
let backgroundSourceImage = null;
let backgroundCutoutImage = null;
let backgroundObjectUrls = [];
let isRestoring = false;
let lastBrushPoint = null;
let isProcessing = false;
let artSearchPage = 1;
let artSearchKey = "";
let artHasMore = false;
let isArtSearching = false;
let outlinePreviewSvg = "";
let outlinePreviewSource = null;
let outlinePreviewController = null;
let outlinePreviewRequestId = 0;
let outlinePreviewObjectUrl = null;

function resetBackgroundEditor() {
  backgroundReady = false;
  backgroundSourceImage = null;
  backgroundCutoutImage = null;
  backgroundObjectUrls.forEach((url) => URL.revokeObjectURL(url));
  backgroundObjectUrls = [];
  backgroundEditor.hidden = true;
  const context = backgroundCanvas.getContext("2d");
  context.clearRect(0, 0, backgroundCanvas.width, backgroundCanvas.height);
  backgroundCanvas.width = 0;
  backgroundCanvas.height = 0;
}

function clearOutlinePreview() {
  outlinePreviewRequestId += 1;
  outlinePreviewController?.abort();
  outlinePreviewController = null;
  outlinePreviewSource = null;
  outlinePreviewSvg = "";
  outlinePreview.hidden = true;
  outlinePreviewFileLabel.textContent = "";
  outlinePreviewStatus.textContent = "";
  outlinePreviewImage.removeAttribute("src");
  if (outlinePreviewObjectUrl) {
    URL.revokeObjectURL(outlinePreviewObjectUrl);
    outlinePreviewObjectUrl = null;
  }
}

function renderOutlinePreview() {
  const parsed = new DOMParser().parseFromString(outlinePreviewSvg, "image/svg+xml");
  const svg = parsed.documentElement;
  const group = svg.querySelector("g");
  if (parsed.querySelector("parsererror") || !group) {
    throw new Error("The server returned an invalid outline preview.");
  }

  const originalStrokeWidth = Number(group.getAttribute("stroke-width"));
  const originalPadding = originalStrokeWidth / 2 + 1;
  const canvasWidth = Number(svg.getAttribute("width")) - originalPadding * 2;
  const canvasHeight = Number(svg.getAttribute("height")) - originalPadding * 2;
  const strokeWidth = Number(document.querySelector("#stroke-width").value);
  const padding = strokeWidth / 2 + 1;
  const offset = padding - originalPadding;
  const width = canvasWidth + padding * 2;
  const height = canvasHeight + padding * 2;
  if (![canvasWidth, canvasHeight, width, height].every(Number.isFinite) || canvasWidth <= 0 || canvasHeight <= 0) {
    throw new Error("The server returned invalid preview dimensions.");
  }

  group.setAttribute("stroke", document.querySelector("#stroke-color").value);
  group.setAttribute("stroke-width", String(strokeWidth));
  group.setAttribute(
    "stroke-dasharray",
    `${document.querySelector("#dash-length").value} ${document.querySelector("#dash-gap").value}`,
  );
  group.setAttribute("transform", offset ? `translate(${offset} ${offset})` : "");
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

  if (outlinePreviewObjectUrl) URL.revokeObjectURL(outlinePreviewObjectUrl);
  outlinePreviewObjectUrl = URL.createObjectURL(
    new Blob([new XMLSerializer().serializeToString(svg)], { type: "image/svg+xml" }),
  );
  outlinePreviewImage.src = outlinePreviewObjectUrl;
}

function updateOutlinePreviewStyle() {
  document.querySelector("#dash-length-value").textContent = `${document.querySelector("#dash-length").value} px`;
  document.querySelector("#dash-gap-value").textContent = `${document.querySelector("#dash-gap").value} px`;
  document.querySelector("#stroke-width-value").textContent = `${document.querySelector("#stroke-width").value} px`;
  if (!outlinePreviewSvg) return;
  try {
    renderOutlinePreview();
    outlinePreviewStatus.textContent = "";
  } catch (error) {
    outlinePreviewStatus.textContent = error.message || "Could not update the outline preview.";
  }
}

async function updateOutlinePreview() {
  if (operation !== "outline" || !selectedFiles.length) {
    clearOutlinePreview();
    return;
  }

  const file = selectedFiles[0].file;
  outlinePreview.hidden = false;
  outlinePreviewFileLabel.textContent = selectedFiles.length > 1
    ? `${file.name} · first of ${selectedFiles.length}`
    : file.name;
  if (file === outlinePreviewSource && outlinePreviewSvg) {
    updateOutlinePreviewStyle();
    return;
  }
  if (file === outlinePreviewSource && outlinePreviewController) return;

  outlinePreviewController?.abort();
  if (outlinePreviewObjectUrl) {
    URL.revokeObjectURL(outlinePreviewObjectUrl);
    outlinePreviewObjectUrl = null;
  }
  outlinePreviewImage.removeAttribute("src");
  outlinePreviewSvg = "";
  outlinePreviewSource = file;
  outlinePreviewStatus.textContent = "Generating an accurate preview…";

  const requestId = ++outlinePreviewRequestId;
  const controller = new AbortController();
  outlinePreviewController = controller;
  const formData = new FormData();
  formData.append("operation", "dashed_outline");
  formData.append("outline_format", "svg");
  formData.append("dash_length", document.querySelector("#dash-length").value);
  formData.append("dash_gap", document.querySelector("#dash-gap").value);
  formData.append("stroke_width", document.querySelector("#stroke-width").value);
  formData.append("color", document.querySelector("#stroke-color").value);
  formData.append("images", file, file.name);

  try {
    const response = await fetch("/api/convert", {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });
    const responseText = await response.text();
    if (!response.ok) {
      let message = "Could not generate the outline preview.";
      try {
        message = JSON.parse(responseText).error || message;
      } catch {
        message = response.statusText || message;
      }
      throw new Error(message);
    }
    if (requestId !== outlinePreviewRequestId) return;
    outlinePreviewSvg = responseText;
    updateOutlinePreviewStyle();
  } catch (error) {
    if (error.name !== "AbortError" && requestId === outlinePreviewRequestId) {
      outlinePreviewSvg = "";
      outlinePreviewStatus.textContent = error.message || "Could not generate the outline preview.";
    }
  } finally {
    if (requestId === outlinePreviewRequestId) outlinePreviewController = null;
  }
}

function loadImage(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const image = new Image();
    image.onload = () => resolve({ image, url });
    image.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("Could not display the image. Try another file."));
    };
    image.src = url;
  });
}

function isBatchSelection() {
  if (operation === "background") return false;
  return selectedFiles.length > 1 || selectedFiles.some(({ relativePath }) => /[\\/]/.test(relativePath));
}

function isSupportedFile(file, tool) {
  const extension = file.name.split(".").pop().toLowerCase();
  if (tool === "svg") return extension === "png" && (!file.type || file.type === "image/png");
  if (tool === "outline") return ["png", "svg"].includes(extension);
  if (tool === "background") return ["png", "jpg", "jpeg", "webp"].includes(extension);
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
  document.querySelector("#file-name").textContent = operation === "background" && count
    ? selectedFiles[0].file.name
    : `${count} ${count === 1 ? "file" : "files"} selected`;
  document.querySelector("#file-size").textContent = operation === "background"
    ? `${formattedSize} · one image at a time`
    : `${formattedSize} · folder paths retained in ZIP`;

  const fileList = document.querySelector("#file-list");
  fileList.hidden = operation === "background";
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
  convertButton.disabled = count === 0 || isProcessing;
  uploadBox.setAttribute(
    "aria-label",
    operation === "background" ? "Select or drop one photo" : "Select or drop multiple images and folders",
  );
  document.querySelector("#button-label").textContent = backgroundReady
    ? "Download transparent PNG"
    : isBatchSelection()
      ? "Export ZIP"
      : toolContent[operation].button;
  document.querySelector("#upload-main").textContent = count
    ? operation === "background" ? "Remove this photo or choose another" : "Drop more files or folders to add them"
    : operation === "background" ? "Drop a photo here" : "Drop multiple images or folders here";
  artResults.querySelectorAll("button[data-art-id]").forEach((button) => {
    button.disabled = isProcessing;
  });
}

function renderArtResults(results, append = false) {
  if (!append) artResults.replaceChildren();
  results.forEach((artwork) => {
    const card = document.createElement("article");
    card.className = "art-card";
    const imageBox = document.createElement("div");
    imageBox.className = "art-card-image";
    if (artwork.thumbnail) {
      const image = document.createElement("img");
      image.src = artwork.thumbnail;
      image.alt = artwork.title;
      image.loading = "lazy";
      image.referrerPolicy = "no-referrer";
      image.addEventListener("error", () => {
        image.remove();
        imageBox.textContent = "Public-domain artwork";
      }, { once: true });
      imageBox.append(image);
    } else {
      imageBox.textContent = "Public-domain artwork";
    }

    const body = document.createElement("div");
    body.className = "art-card-body";
    const title = document.createElement("p");
    title.className = "art-card-title";
    title.textContent = artwork.title;
    title.title = artwork.title;
    const metadata = document.createElement("p");
    metadata.className = "art-card-meta";
    metadata.textContent = [artwork.artist, artwork.date].filter(Boolean).join(" · ");
    const source = document.createElement("a");
    source.className = "art-card-source";
    source.href = artwork.detail_url;
    source.target = "_blank";
    source.rel = "noopener noreferrer";
    const sourceLabels = {
      met: "The Met · Public domain",
      cma: "Cleveland Museum of Art · CC0",
      commons: `Wikimedia Commons · ${artwork.license}`,
    };
    source.textContent = sourceLabels[artwork.provider] || "Public-domain artwork";
    const action = document.createElement("button");
    action.className = "browse-button secondary";
    action.type = "button";
    action.dataset.artProvider = artwork.provider;
    action.dataset.artId = String(artwork.id);
    action.dataset.artTitle = artwork.title;
    action.textContent = "Add to Frame TV";
    action.disabled = isProcessing;
    body.append(title, metadata, source, action);
    card.append(imageBox, body);
    artResults.append(card);
  });
  artLoadMore.hidden = !artHasMore;
}

async function searchArtworks(append = false) {
  if (isArtSearching) return;
  const query = artQuery.value.trim();
  const category = artCategory.value;
  if (!query && !category) {
    artStatus.textContent = "Enter a search term or choose a category.";
    return;
  }
  const searchKey = `${category}\u0000${query}`;
  const loadNextPage = append && searchKey === artSearchKey;
  const page = loadNextPage ? artSearchPage + 1 : 1;
  if (!loadNextPage) {
    artHasMore = false;
    artResults.replaceChildren();
    artLoadMore.hidden = true;
  }

  isArtSearching = true;
  artSearchButton.disabled = true;
  artLoadMore.disabled = true;
  artStatus.textContent = "Searching The Met, Cleveland Museum of Art, and Wikimedia Commons…";
  try {
    const params = new URLSearchParams({ q: query, category, page: String(page) });
    const response = await fetch(`/api/art/search?${params}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Art search failed.");
    const results = Array.isArray(data.results) ? data.results : [];
    artHasMore = Boolean(data.has_more);
    artSearchPage = page;
    artSearchKey = searchKey;
    renderArtResults(results, loadNextPage);
    const errors = Array.isArray(data.errors)
      ? data.errors.map(({ source, message }) => `${source}: ${message}`)
      : [];
    artStatus.textContent = errors.length
      ? errors.join(" ")
      : results.length
        ? `${results.length} public-domain work${results.length === 1 ? "" : "s"} found.`
        : "No matching public-domain works were found.";
  } catch (error) {
    artStatus.textContent = error.message || "Art search failed. Please try again.";
  } finally {
    isArtSearching = false;
    artSearchButton.disabled = false;
    artLoadMore.disabled = false;
  }
}

async function addPublicArtwork(provider, objectId, title) {
  if (isProcessing || operation !== "frame") return;
  const providerNames = {
    met: "The Met",
    cma: "the Cleveland Museum of Art",
    commons: "Wikimedia Commons",
  };
  const providerName = providerNames[provider];
  if (!providerName) return;
  const artworkKey = `${provider}:${objectId}`;
  if (selectedFiles.some((selection) => selection.artworkKey === artworkKey)) {
    artStatus.textContent = `“${title}” is already in your selection.`;
    return;
  }
  isProcessing = true;
  updateSelection();
  artStatus.textContent = `Downloading “${title}” from ${providerName}…`;
  try {
    const response = await fetch(`/api/artworks/${provider}/${encodeURIComponent(objectId)}`);
    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || "The artwork could not be added.");
    }
    const blob = await response.blob();
    if (blob.size > MAX_FILE_SIZE) throw new Error("The selected artwork exceeds the 20 MB image limit.");
    if (operation !== "frame") return;
    const extension = { "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp" }[blob.type];
    if (!extension) throw new Error("The source returned an unsupported image format.");
    const safeTitle = title.replace(/[\\/:*?"<>|]+/g, "-").trim().slice(0, 100) || `${provider}-artwork`;
    const filename = `${safeTitle}.${extension}`;
    const file = new File([blob], filename, { type: blob.type });
    if (!addFiles([{ file, relativePath: file.name, artworkKey }])) {
      artStatus.textContent = statusMessage.textContent || "The artwork could not be added. Remove files and try again.";
      return;
    }
    artStatus.textContent = `“${title}” added from ${providerName}. Select more art or export your Frame TV image.`;
  } catch (error) {
    artStatus.textContent = error.message || "The artwork could not be added.";
  } finally {
    isProcessing = false;
    updateSelection();
  }
}

function setOperation(nextOperation) {
  if (operation === nextOperation) return;
  resetBackgroundEditor();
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
  fileInput.multiple = operation !== "background";
  document.querySelector("#browse-folder").hidden = operation === "background";
  formatOptions.hidden = operation === "svg" || operation === "outline" || operation === "background" || operation === "frame";
  resizeOptions.hidden = operation !== "resize";
  outlineOptions.hidden = operation !== "outline";
  formatNote.textContent = content.note;
  artBrowser.hidden = operation !== "frame";
  backgroundEditor.hidden = true;
  statusMessage.textContent = "";
  statusMessage.classList.remove("success");

  let compatibleFiles = selectedFiles.filter(({ file }) => isSupportedFile(file, operation));
  if (operation === "background" && compatibleFiles.length > 1) {
    compatibleFiles = compatibleFiles.slice(0, 1);
    statusMessage.textContent = "Background removal works with one image at a time; extra selections were removed.";
  } else if (compatibleFiles.length !== selectedFiles.length) {
    statusMessage.textContent = "Some selected files were removed because this tool does not support them.";
  }
  if (compatibleFiles.length !== selectedFiles.length) selectedFiles = compatibleFiles;
  updateSelection();
  updateOutlinePreview();
}

function addFiles(items) {
  const knownFiles = new Set(
    selectedFiles.map(({ file, relativePath, artworkKey }) => (
      artworkKey ? `artwork:${artworkKey}` : `${relativePath}:${file.size}:${file.lastModified}`
    )),
  );
  let skipped = 0;
  let added = 0;
  for (const item of items) {
    const { file, relativePath = file.name, artworkKey } = item;
    const key = artworkKey
      ? `artwork:${artworkKey}`
      : `${relativePath}:${file.size}:${file.lastModified}`;
    if (knownFiles.has(key)) continue;
    if (!isSupportedFile(file, operation) || file.size > MAX_FILE_SIZE) {
      skipped += 1;
      continue;
    }
    if (operation === "background" && selectedFiles.length >= 1) {
      skipped += 1;
      continue;
    }
    const totalSize = selectedFiles.reduce((sum, selected) => sum + selected.file.size, 0);
    if (selectedFiles.length >= MAX_BATCH_FILES || totalSize + file.size > MAX_BATCH_SIZE) {
      skipped += 1;
      continue;
    }
    selectedFiles.push({ file, relativePath, artworkKey });
    knownFiles.add(key);
    added += 1;
    resetBackgroundEditor();
  }
  updateSelection();
  statusMessage.classList.remove("success");
  statusMessage.textContent = skipped
    ? `${skipped} file${skipped === 1 ? "" : "s"} skipped (unsupported, over the size limit, or batch is full).`
    : "";
  updateOutlinePreview();
  return added;
}

function clearFiles() {
  resetBackgroundEditor();
  selectedFiles = [];
  fileInput.value = "";
  folderInput.value = "";
  updateSelection();
  updateOutlinePreview();
  statusMessage.textContent = "";
}

function makeBrushPath(start, end, radius) {
  const path = new Path2D();
  const distance = Math.hypot(end.x - start.x, end.y - start.y);
  const steps = Math.max(1, Math.ceil(distance / Math.max(radius / 2, 1)));
  for (let index = 0; index <= steps; index += 1) {
    const progress = index / steps;
    const x = start.x + (end.x - start.x) * progress;
    const y = start.y + (end.y - start.y) * progress;
    path.moveTo(x + radius, y);
    path.arc(x, y, radius, 0, Math.PI * 2);
  }
  return path;
}

function canvasPoint(event) {
  const bounds = backgroundCanvas.getBoundingClientRect();
  return {
    x: (event.clientX - bounds.left) * backgroundCanvas.width / bounds.width,
    y: (event.clientY - bounds.top) * backgroundCanvas.height / bounds.height,
  };
}

function restoreBrushStroke(start, end) {
  const radius = Number(restoreBrushSize.value) / 2;
  const context = backgroundCanvas.getContext("2d");
  context.save();
  context.clip(makeBrushPath(start, end, radius));
  context.drawImage(backgroundSourceImage, 0, 0, backgroundCanvas.width, backgroundCanvas.height);
  context.restore();
}

async function showBackgroundEditor(file, cutoutBlob) {
  resetBackgroundEditor();
  try {
    const source = await loadImage(file);
    backgroundSourceImage = source.image;
    backgroundObjectUrls.push(source.url);
    const cutout = await loadImage(cutoutBlob);
    backgroundCutoutImage = cutout.image;
    backgroundObjectUrls.push(cutout.url);
  } catch (error) {
    resetBackgroundEditor();
    throw error;
  }

  backgroundCanvas.width = backgroundCutoutImage.naturalWidth;
  backgroundCanvas.height = backgroundCutoutImage.naturalHeight;
  backgroundCanvas.getContext("2d").drawImage(
    backgroundCutoutImage,
    0,
    0,
    backgroundCanvas.width,
    backgroundCanvas.height,
  );
  backgroundReady = true;
  backgroundEditor.hidden = false;
  updateSelection();
}

function downloadBackgroundPng() {
  return new Promise((resolve, reject) => {
    backgroundCanvas.toBlob((blob) => {
      if (!blob) {
        reject(new Error("Could not create the PNG download. Try a smaller image."));
        return;
      }
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const sourceName = selectedFiles[0].file.name.replace(/\.[^.]+$/, "");
      link.href = url;
      link.download = `${sourceName}-background-removed.png`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      resolve();
    }, "image/png");
  });
}

backgroundCanvas.addEventListener("pointerdown", (event) => {
  if (!backgroundReady) return;
  event.preventDefault();
  backgroundCanvas.setPointerCapture(event.pointerId);
  isRestoring = true;
  lastBrushPoint = canvasPoint(event);
  restoreBrushStroke(lastBrushPoint, lastBrushPoint);
});
backgroundCanvas.addEventListener("pointermove", (event) => {
  if (!isRestoring || !lastBrushPoint) return;
  const point = canvasPoint(event);
  restoreBrushStroke(lastBrushPoint, point);
  lastBrushPoint = point;
});
for (const eventName of ["pointerup", "pointercancel", "lostpointercapture"]) {
  backgroundCanvas.addEventListener(eventName, () => {
    isRestoring = false;
    lastBrushPoint = null;
  });
}
restoreBrushSize.addEventListener("input", () => {
  document.querySelector("#restore-brush-value").textContent = `${restoreBrushSize.value} px`;
});
document.querySelector("#reset-background-edits").addEventListener("click", () => {
  if (!backgroundCutoutImage) return;
  const context = backgroundCanvas.getContext("2d");
  context.clearRect(0, 0, backgroundCanvas.width, backgroundCanvas.height);
  context.drawImage(backgroundCutoutImage, 0, 0);
});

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
for (const input of [
  document.querySelector("#dash-length"),
  document.querySelector("#dash-gap"),
  document.querySelector("#stroke-width"),
  document.querySelector("#stroke-color"),
]) {
  input.addEventListener("input", updateOutlinePreviewStyle);
}
artSearchForm.addEventListener("submit", (event) => {
  event.preventDefault();
  searchArtworks();
});
artLoadMore.addEventListener("click", () => searchArtworks(true));
artResults.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-art-id]");
  if (!button || button.disabled) return;
  addPublicArtwork(button.dataset.artProvider, button.dataset.artId, button.dataset.artTitle);
});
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
  if (!selectedFiles.length || isProcessing) return;
  const filesForExport = [...selectedFiles];
  const operationForExport = operation;
  const batch = filesForExport.length > 1 || filesForExport.some(({ relativePath }) => /[\\/]/.test(relativePath));
  if (operationForExport === "background" && backgroundReady) {
    isProcessing = true;
    updateSelection();
    updateOutlinePreviewStyle();
    try {
      await downloadBackgroundPng();
      statusMessage.textContent = "Your transparent PNG download is ready.";
      statusMessage.classList.add("success");
    } catch (error) {
      statusMessage.textContent = error.message || "Could not create the PNG download.";
      statusMessage.classList.remove("success");
    } finally {
      isProcessing = false;
      updateSelection();
    }
    return;
  }
  const outputFormat = operationForExport === "frame"
    ? "jpg"
    : operationForExport === "outline"
      ? document.querySelector("#outline-format").value
      : operationForExport === "svg"
        ? "svg"
        : document.querySelector("#format-select").value;
  const formData = new FormData();
  const endpoint = operationForExport === "background" ? "/api/background/remove" : "/api/convert";
  if (operationForExport === "background") {
    formData.append("image", filesForExport[0].file, filesForExport[0].file.name);
  } else {
    const apiOperation = operationForExport === "outline"
      ? "dashed_outline"
      : operationForExport === "frame"
        ? "frame_tv"
        : operationForExport;
    formData.append("operation", apiOperation);
    filesForExport.forEach(({ file, relativePath }) => {
      formData.append("images", file, file.name);
      formData.append("relative_paths", relativePath);
    });
  }
  if (
    operationForExport !== "svg"
    && operationForExport !== "outline"
    && operationForExport !== "background"
    && operationForExport !== "frame"
  ) {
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

  isProcessing = true;
  updateSelection();
  document.querySelector("#button-label").textContent = "Working…";
  statusMessage.classList.remove("success");
  statusMessage.textContent = operationForExport === "background"
    ? "Removing the background on the server. First use may take longer while the model downloads…"
    : `Processing ${filesForExport.length} file${filesForExport.length === 1 ? "" : "s"} on the server…`;
  try {
    const response = await fetch(endpoint, { method: "POST", body: formData });
    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || "Conversion failed. Please try again.");
    }
    const blob = await response.blob();
    if (operationForExport === "background") {
      if (operation !== operationForExport || selectedFiles[0]?.file !== filesForExport[0].file) return;
      await showBackgroundEditor(filesForExport[0].file, blob);
      statusMessage.textContent = "Cutout ready. Paint over details you want to restore, then download the PNG.";
      statusMessage.classList.add("success");
      return;
    }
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
    isProcessing = false;
    updateSelection();
  }
});

updateSelection();
