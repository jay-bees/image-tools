from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
from pathlib import PurePosixPath
import re
from tempfile import SpooledTemporaryFile
from threading import Lock
import zipfile

import cairosvg
import cv2
import numpy as np
import vtracer
from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException
from flask import Flask, jsonify, render_template, request, send_file
from PIL import Image, UnidentifiedImageError
from rembg import new_session, remove as rembg_remove
from requests.exceptions import RequestException
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename
from xml.etree.ElementTree import ParseError

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 205 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000

OUTPUT_FORMATS = {
    "png": ("PNG", "image/png"),
    "jpeg": ("JPEG", "image/jpeg"),
    "webp": ("WEBP", "image/webp"),
}
MAX_RESIZE_DIMENSION = 10_000
MAX_OUTLINE_RASTER_DIMENSION = 2048
MAX_OUTLINE_PNG_DIMENSION = 4096
MAX_OUTLINE_PNG_PIXELS = 16_000_000
MAX_UPLOAD_FILE_SIZE = 20 * 1024 * 1024
MAX_BATCH_FILES = 100
MAX_BATCH_OUTPUT_SIZE = 500 * 1024 * 1024
BACKGROUND_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_SVG_NUMBER = re.compile(r"[-+]?(?:\d*\.)?\d+(?:[eE][-+]?\d+)?")
SVG_EXTERNAL_REFERENCE = re.compile(r"url\(\s*(['\"]?)(?!#)[^)]*\)", re.IGNORECASE)
SVG_DIMENSION = re.compile(r"^\s*([-+]?(?:\d*\.)?\d+(?:[eE][-+]?\d+)?)(px|in|cm|mm|pt|pc)?\s*$")
SVG_FORBIDDEN_ELEMENTS = {
    "animate",
    "animateMotion",
    "animateTransform",
    "audio",
    "embed",
    "feImage",
    "foreignObject",
    "iframe",
    "image",
    "object",
    "script",
    "set",
    "video",
}
_BACKGROUND_SESSION = None
_BACKGROUND_SESSION_LOCK = Lock()
_BACKGROUND_INFERENCE_LOCK = Lock()


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/health")
def health():
    return jsonify(status="ok")


def _background_session():
    global _BACKGROUND_SESSION
    if _BACKGROUND_SESSION is None:
        with _BACKGROUND_SESSION_LOCK:
            if _BACKGROUND_SESSION is None:
                _BACKGROUND_SESSION = new_session("u2net")
    return _BACKGROUND_SESSION


def _background_cutout(image: Image.Image) -> bytes:
    with _BACKGROUND_INFERENCE_LOCK:
        cutout = rembg_remove(
            image.convert("RGB"),
            session=_background_session(),
            putalpha=True,
            post_process_mask=True,
        )
    if not isinstance(cutout, Image.Image):
        raise RuntimeError("The background model returned an unsupported image result.")
    output = BytesIO()
    cutout.save(output, format="PNG")
    return output.getvalue()


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(error="Upload is too large. Maximum total upload size is 200 MB."), 413


def _read_image(image_data):
    try:
        image = Image.open(BytesIO(image_data))
        if image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError("Images must be 40 million pixels or smaller.")
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError("This file is not a supported image.") from None
    return image


def _download_name(filename: str, suffix: str) -> str:
    safe_name = secure_filename(Path(filename or "image").stem) or "image"
    return f"{safe_name}.{suffix}"


def _svg_dimension(value: str | None, fallback: float) -> float:
    if not value:
        return fallback
    match = SVG_DIMENSION.fullmatch(value)
    if not match:
        return fallback
    number = float(match.group(1))
    unit = match.group(2)
    unit_scale = {"in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4, "pt": 96 / 72, "pc": 16}
    return number * unit_scale.get(unit, 1)


def _svg_canvas(root) -> tuple[float, float]:
    view_box = root.get("viewBox")
    if view_box:
        values = [float(value) for value in MAX_SVG_NUMBER.findall(view_box)]
        if len(values) != 4 or not all(math.isfinite(value) for value in values):
            raise ValueError("The SVG has an invalid viewBox.")
        width, height = values[2:]
    else:
        width = _svg_dimension(root.get("width"), 300)
        height = _svg_dimension(root.get("height"), 150)
    if not (0 < width <= 100_000 and 0 < height <= 100_000):
        raise ValueError("The SVG canvas dimensions must be between 0 and 100,000 units.")
    return width, height


def _svg_alpha(svg_data: bytes) -> tuple[np.ndarray, float, float]:
    if re.search(rb"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet", svg_data, re.IGNORECASE):
        raise ValueError("SVG files with external declarations or stylesheets are not supported.")
    try:
        root = SafeElementTree.fromstring(
            svg_data,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except (DefusedXmlException, ParseError):
        raise ValueError("This SVG file is invalid or contains unsafe XML.") from None

    if root.tag.rsplit("}", 1)[-1] != "svg":
        raise ValueError("Choose a valid SVG file.")
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1]
        if name in SVG_FORBIDDEN_ELEMENTS:
            raise ValueError("SVGs containing scripts, embedded images, or active content are not supported.")
        for attribute, value in element.attrib.items():
            if attribute.rsplit("}", 1)[-1] == "href" and not value.strip().startswith("#"):
                raise ValueError("SVGs with external file references are not supported.")
            if SVG_EXTERNAL_REFERENCE.search(value) or re.search(r"@import", value, re.IGNORECASE):
                raise ValueError("SVGs with external file references are not supported.")
        if element.text and (
            SVG_EXTERNAL_REFERENCE.search(element.text)
            or re.search(r"@import", element.text, re.IGNORECASE)
        ):
            raise ValueError("SVGs with external file references are not supported.")

    width, height = _svg_canvas(root)
    raster_width = max(1, round(MAX_OUTLINE_RASTER_DIMENSION * width / max(width, height)))
    raster_height = max(1, round(MAX_OUTLINE_RASTER_DIMENSION * height / max(width, height)))
    try:
        raster_data = cairosvg.svg2png(
            bytestring=svg_data,
            output_width=raster_width,
            output_height=raster_height,
        )
        with Image.open(BytesIO(raster_data)) as image:
            alpha = np.asarray(image.convert("RGBA").getchannel("A"))
    except (OSError, TypeError, ValueError, cairosvg.helpers.PointError):
        raise ValueError("The SVG could not be rendered. Check that it contains supported vector artwork.") from None
    return alpha, width, height


def _outline_mask(image_data: bytes, filename: str) -> tuple[np.ndarray, float, float]:
    if Path(filename).suffix.lower() == ".svg" or image_data.lstrip().startswith(b"<"):
        return _svg_alpha(image_data)

    image = _read_image(image_data)
    if image.format != "PNG":
        raise ValueError("Choose a transparent PNG or an SVG file.")
    rgba = image.convert("RGBA")
    alpha = np.asarray(rgba.getchannel("A"))
    if alpha.min() == 255:
        raise ValueError("Choose a PNG with transparent pixels around the artwork.")
    height, width = alpha.shape
    if max(width, height) > MAX_OUTLINE_RASTER_DIMENSION:
        scale = MAX_OUTLINE_RASTER_DIMENSION / max(width, height)
        resized = Image.fromarray(alpha).resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            Image.Resampling.LANCZOS,
        )
        alpha = np.asarray(resized)
    return alpha, float(width), float(height)


def _dashed_outline(
    image_data: bytes,
    filename: str,
    output_format: str,
    dash_length: float,
    dash_gap: float,
    stroke_width: float,
    color: str,
) -> tuple[bytes, str, str]:
    if output_format not in ("svg", "png"):
        raise ValueError("Choose SVG or PNG as the dashed outline output format.")
    if not (1 <= dash_length <= 500 and 1 <= dash_gap <= 500 and 0.5 <= stroke_width <= 100):
        raise ValueError("Dash length and gap must be 1–500; stroke width must be 0.5–100.")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("Choose a valid 6-digit hex stroke color.")

    alpha, canvas_width, canvas_height = _outline_mask(image_data, filename)
    mask = np.where(alpha > 8, 255, 0).astype(np.uint8)
    contours, _hierarchy = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        raise ValueError("No visible artwork was found in that file.")

    height, width = mask.shape
    scale_x = canvas_width / width
    scale_y = canvas_height / height
    padding = stroke_width / 2 + 1
    paths = []
    for contour in contours:
        if abs(cv2.contourArea(contour)) < 1:
            continue
        simplified = cv2.approxPolyDP(contour, 0.6, True).reshape(-1, 2)
        if len(simplified) < 3:
            continue
        commands = [
            f"{'M' if index == 0 else 'L'}{point[0] * scale_x + padding:.2f},{point[1] * scale_y + padding:.2f}"
            for index, point in enumerate(simplified)
        ]
        paths.append(f'<path d="{" ".join(commands)} Z"/>')
    if not paths:
        raise ValueError("No clear outline was found. Try a larger or simpler image.")

    svg_width = canvas_width + padding * 2
    svg_height = canvas_height + padding * 2
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_width:g}" height="{svg_height:g}" '
        f'viewBox="0 0 {svg_width:g} {svg_height:g}">\n'
        f'<g fill="none" stroke="{color}" stroke-width="{stroke_width:g}" '
        f'stroke-dasharray="{dash_length:g} {dash_gap:g}" stroke-linecap="round" stroke-linejoin="round">\n'
        + "\n".join(paths)
        + "\n</g>\n</svg>\n"
    )
    safe_stem = secure_filename(Path(filename).stem) or "image"
    if output_format == "svg":
        return svg.encode("utf-8"), f"{safe_stem}-dashed-outline.svg", "image/svg+xml"

    scale = min(
        1,
        MAX_OUTLINE_PNG_DIMENSION / max(svg_width, svg_height),
        math.sqrt(MAX_OUTLINE_PNG_PIXELS / (svg_width * svg_height)),
    )
    output_width = max(1, round(svg_width * scale))
    output_height = max(1, round(svg_height * scale))
    try:
        png = cairosvg.svg2png(
            bytestring=svg.encode("utf-8"),
            output_width=output_width,
            output_height=output_height,
        )
    except (OSError, TypeError, ValueError, cairosvg.helpers.PointError):
        raise ValueError("The dashed outline could not be rendered as PNG.") from None
    return png, f"{safe_stem}-dashed-outline.png", "image/png"


def _process_image(image_data: bytes, filename: str, operation: str) -> tuple[bytes, str, str]:
    if operation == "dashed_outline":
        try:
            dash_length = float(request.form.get("dash_length", ""))
            dash_gap = float(request.form.get("dash_gap", ""))
            stroke_width = float(request.form.get("stroke_width", ""))
        except ValueError:
            raise ValueError("Enter valid dash length, gap, and stroke width values.") from None
        return _dashed_outline(
            image_data,
            filename,
            request.form.get("outline_format", "svg").lower(),
            dash_length,
            dash_gap,
            stroke_width,
            request.form.get("color", "#000000"),
        )

    image = _read_image(image_data)
    if operation == "svg":
        if image.format != "PNG":
            raise ValueError("The PNG to SVG tool accepts PNG files only.")
        if image.convert("RGBA").getchannel("A").getextrema()[0] == 255:
            raise ValueError("Choose a PNG with transparent pixels for vector conversion.")
        try:
            svg = vtracer.Config(
                mode="spline",
                hierarchical="stacked",
                max_colors=16,
                filter_speckle=4,
            ).convert_bytes(image_data, format="png")
        except (OSError, RequestException, RuntimeError, ValueError):
            raise ValueError("The PNG could not be vectorized. Try a smaller or simpler image.") from None
        return svg.encode("utf-8"), _download_name(filename, "svg"), "image/svg+xml"

    if operation == "resize":
        try:
            width = int(request.form.get("width", ""))
            height = int(request.form.get("height", ""))
        except ValueError:
            raise ValueError("Enter a valid width and height.") from None
        if not (1 <= width <= MAX_RESIZE_DIMENSION and 1 <= height <= MAX_RESIZE_DIMENSION):
            raise ValueError(f"Width and height must be between 1 and {MAX_RESIZE_DIMENSION} pixels.")
        image.thumbnail((width, height), Image.Resampling.LANCZOS)
        output_format = request.form.get("format", "png").lower()
    elif operation == "format":
        output_format = request.form.get("format", "").lower()
    else:
        raise ValueError("Choose a supported image tool.")

    if output_format not in OUTPUT_FORMATS:
        raise ValueError("Choose PNG, JPEG, or WebP as the output format.")

    pil_format, mimetype = OUTPUT_FORMATS[output_format]
    if pil_format == "JPEG" and image.mode not in ("RGB", "L"):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background

    output = BytesIO()
    save_options = {"quality": 90} if pil_format in ("JPEG", "WEBP") else {}
    try:
        image.save(output, format=pil_format, **save_options)
    except (OSError, ValueError):
        raise ValueError("The image could not be saved in that format.") from None
    return output.getvalue(), _download_name(filename, output_format), mimetype


def _archive_path(relative_path: str, output_filename: str) -> str:
    parts = PurePosixPath(relative_path.replace("\\", "/")).parts
    directories = [
        secure_filename(part)
        for part in parts[:-1]
        if part not in ("", ".", "..", "/")
    ]
    return PurePosixPath(*directories, output_filename).as_posix()


def _unique_archive_path(path: str, used_paths: set[str]) -> str:
    if path not in used_paths:
        used_paths.add(path)
        return path
    parent = PurePosixPath(path).parent
    filename = PurePosixPath(path).name
    stem, suffix = Path(filename).stem, Path(filename).suffix
    index = 2
    while True:
        unique_name = f"{stem} ({index}){suffix}"
        candidate = (parent / unique_name).as_posix()
        if candidate not in used_paths:
            used_paths.add(candidate)
            return candidate
        index += 1


@app.post("/api/convert")
def convert():
    uploads = request.files.getlist("images") or request.files.getlist("image")
    if not uploads or any(not upload.filename for upload in uploads):
        return jsonify(error="Choose an image to continue."), 400
    if len(uploads) > MAX_BATCH_FILES:
        return jsonify(error=f"Choose no more than {MAX_BATCH_FILES} files per batch."), 400
    relative_paths = request.form.getlist("relative_paths")
    if relative_paths and len(relative_paths) != len(uploads):
        return jsonify(error="The upload paths do not match the selected files."), 400
    if not relative_paths:
        relative_paths = [upload.filename for upload in uploads]
    operation = request.form.get("operation", "")

    is_batch = len(uploads) > 1 or any("/" in path or "\\" in path for path in relative_paths)
    if not is_batch:
        image_data = uploads[0].read(MAX_UPLOAD_FILE_SIZE + 1)
        if len(image_data) > MAX_UPLOAD_FILE_SIZE:
            return jsonify(error="Files must be 20 MB or smaller."), 400
        try:
            result, output_filename, mimetype = _process_image(
                image_data,
                uploads[0].filename,
                operation,
            )
        except ValueError as error:
            return jsonify(error=str(error)), 400
        return send_file(
            BytesIO(result),
            mimetype=mimetype,
            as_attachment=True,
            download_name=output_filename,
        )

    archive = SpooledTemporaryFile(max_size=10 * 1024 * 1024, mode="w+b")
    used_paths = set()
    total_output_size = 0
    try:
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as output_zip:
            for upload, relative_path in zip(uploads, relative_paths):
                image_data = upload.read(MAX_UPLOAD_FILE_SIZE + 1)
                if len(image_data) > MAX_UPLOAD_FILE_SIZE:
                    raise ValueError(f"{relative_path}: files must be 20 MB or smaller.")
                try:
                    result, output_filename, _mimetype = _process_image(
                        image_data,
                        upload.filename,
                        operation,
                    )
                except ValueError as error:
                    raise ValueError(f"{relative_path}: {error}") from None
                total_output_size += len(result)
                if total_output_size > MAX_BATCH_OUTPUT_SIZE:
                    raise ValueError("The batch output exceeds 500 MB. Split it into smaller batches.")
                archive_path = _unique_archive_path(
                    _archive_path(relative_path, output_filename),
                    used_paths,
                )
                output_zip.writestr(archive_path, result)
    except ValueError as error:
        archive.close()
        return jsonify(error=str(error)), 400
    archive.seek(0)
    response = send_file(
        archive,
        mimetype="application/zip",
        as_attachment=True,
        download_name="converted-images.zip",
    )
    response.call_on_close(archive.close)
    return response


@app.post("/api/background/remove")
def remove_background():
    uploads = request.files.getlist("image")
    if len(uploads) != 1 or not uploads[0].filename:
        return jsonify(error="Choose one image to remove its background."), 400
    image_data = uploads[0].read(MAX_UPLOAD_FILE_SIZE + 1)
    if len(image_data) > MAX_UPLOAD_FILE_SIZE:
        return jsonify(error="Files must be 20 MB or smaller."), 400
    try:
        image = _read_image(image_data)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    if image.format not in BACKGROUND_IMAGE_FORMATS:
        return jsonify(error="Choose a JPEG, PNG, or WebP photo."), 400

    try:
        result = _background_cutout(image)
    except (OSError, RuntimeError, ValueError):
        app.logger.exception("Background removal failed.")
        return jsonify(
            error="Background removal failed. Check server logs and model download access, then try again."
        ), 503

    safe_name = secure_filename(Path(uploads[0].filename).stem) or "image"
    return send_file(
        BytesIO(result),
        mimetype="image/png",
        as_attachment=True,
        download_name=f"{safe_name}-background-removed.png",
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
