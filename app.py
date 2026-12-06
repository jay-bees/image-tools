from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
import re

import cairosvg
import cv2
import numpy as np
import vtracer
from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException
from flask import Flask, jsonify, render_template, request, send_file
from PIL import Image, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename
from xml.etree.ElementTree import ParseError

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000

OUTPUT_FORMATS = {
    "png": ("PNG", "image/png"),
    "jpeg": ("JPEG", "image/jpeg"),
    "webp": ("WEBP", "image/webp"),
}
MAX_RESIZE_DIMENSION = 10_000
MAX_OUTLINE_RASTER_DIMENSION = 2048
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


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/health")
def health():
    return jsonify(status="ok")


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(error="File is too large. Maximum upload size is 20 MB."), 413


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


def _dashed_outline():
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return jsonify(error="Choose a transparent PNG or SVG file to continue."), 400
    image_data = upload.read()
    try:
        alpha, canvas_width, canvas_height = _outline_mask(image_data, upload.filename)
        dash_length = float(request.form.get("dash_length", ""))
        dash_gap = float(request.form.get("dash_gap", ""))
        stroke_width = float(request.form.get("stroke_width", ""))
    except ValueError as error:
        return jsonify(error=str(error)), 400

    if not (1 <= dash_length <= 500 and 1 <= dash_gap <= 500 and 0.5 <= stroke_width <= 100):
        return jsonify(error="Dash length and gap must be 1–500; stroke width must be 0.5–100."), 400
    color = request.form.get("color", "#000000")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        return jsonify(error="Choose a valid 6-digit hex stroke color."), 400

    mask = np.where(alpha > 8, 255, 0).astype(np.uint8)
    contours, _hierarchy = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return jsonify(error="No visible artwork was found in that file."), 400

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
        return jsonify(error="No clear outline was found. Try a larger or simpler image."), 400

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
    safe_stem = secure_filename(Path(upload.filename).stem) or "image"
    return send_file(
        BytesIO(svg.encode("utf-8")),
        mimetype="image/svg+xml",
        as_attachment=True,
        download_name=f"{safe_stem}-dashed-outline.svg",
    )


@app.post("/api/convert")
def convert():
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return jsonify(error="Choose an image to continue."), 400

    operation = request.form.get("operation", "")
    if operation == "dashed_outline":
        return _dashed_outline()

    image_data = upload.read()
    try:
        image = _read_image(image_data)
    except ValueError as error:
        return jsonify(error=str(error)), 400

    if operation == "svg":
        if image.format != "PNG":
            return jsonify(error="The PNG to SVG tool accepts PNG files only."), 400
        if image.convert("RGBA").getchannel("A").getextrema()[0] == 255:
            return jsonify(error="Choose a PNG with transparent pixels for vector conversion."), 400
        try:
            svg = vtracer.Config(
                mode="spline",
                hierarchical="stacked",
                max_colors=16,
                filter_speckle=4,
            ).convert_bytes(image_data, format="png")
        except (OSError, RuntimeError, ValueError):
            return jsonify(error="The PNG could not be vectorized. Try a smaller or simpler image."), 400
        return send_file(
            BytesIO(svg.encode("utf-8")),
            mimetype="image/svg+xml",
            as_attachment=True,
            download_name=_download_name(upload.filename, "svg"),
        )

    if operation == "resize":
        try:
            width = int(request.form.get("width", ""))
            height = int(request.form.get("height", ""))
        except ValueError:
            return jsonify(error="Enter a valid width and height."), 400
        if not (1 <= width <= MAX_RESIZE_DIMENSION and 1 <= height <= MAX_RESIZE_DIMENSION):
            return jsonify(error=f"Width and height must be between 1 and {MAX_RESIZE_DIMENSION} pixels."), 400

        image.thumbnail((width, height), Image.Resampling.LANCZOS)
        output_format = request.form.get("format", "png").lower()
    elif operation == "format":
        output_format = request.form.get("format", "").lower()
    else:
        return jsonify(error="Choose a supported image tool."), 400

    if output_format not in OUTPUT_FORMATS:
        return jsonify(error="Choose PNG, JPEG, or WebP as the output format."), 400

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
        return jsonify(error="The image could not be saved in that format."), 400
    output.seek(0)
    return send_file(
        output,
        mimetype=mimetype,
        as_attachment=True,
        download_name=_download_name(upload.filename, output_format),
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
