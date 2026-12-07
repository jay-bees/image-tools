from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
from pathlib import PurePosixPath
import re
from tempfile import SpooledTemporaryFile
from threading import Lock
from urllib.parse import urlparse
import zipfile

import cairosvg
import cv2
import numpy as np
import requests
import vtracer
from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException
from flask import Flask, jsonify, render_template, request, send_file
from PIL import Image, ImageOps, UnidentifiedImageError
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
FRAME_TV_MIN_WIDTH = 3472
FRAME_TV_MIN_FACTOR = FRAME_TV_MIN_WIDTH // 16
BACKGROUND_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_ART_SEARCH_PAGE = 20
ART_SEARCH_LIMIT = 20
ART_CATEGORIES = {
    "christmas": "Christmas",
    "winter": "Winter",
    "landscapes": "landscape",
    "flowers": "flowers",
    "animals": "animals",
    "still-life": "still life",
    "portraits": "portrait",
}
MET_SEARCH_URL = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
AIC_SEARCH_URL = "https://api.artic.edu/api/v1/artworks/search"
MUSEUM_HEADERS = {
    "User-Agent": "Pixelwork/1.0 (+https://github.com/jay-bees/image-tools)",
    "Accept": "application/json",
}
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


@app.get("/api/art/search")
def search_public_art():
    query = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        return jsonify(error="Choose a valid art search page."), 400
    if len(query) > 100:
        return jsonify(error="Search text must be 100 characters or fewer."), 400
    if category and category not in ART_CATEGORIES:
        return jsonify(error="Choose a supported art category."), 400
    if not query and not category:
        return jsonify(error="Enter a search term or choose a category."), 400
    if not 1 <= page <= MAX_ART_SEARCH_PAGE:
        return jsonify(error=f"Art search pages must be between 1 and {MAX_ART_SEARCH_PAGE}."), 400

    results = []
    errors = []
    has_more = False
    catalog_failures = 0
    try:
        met_results, met_has_more, met_warning = _search_met(query, category, page)
        results.extend(met_results)
        has_more = has_more or met_has_more
        if met_warning:
            errors.append({"source": "The Met", "message": met_warning})
    except MuseumAPIError:
        app.logger.warning("The Met public-art search failed.")
        catalog_failures += 1
        errors.append({"source": "The Met", "message": "The Met search is temporarily unavailable."})

    try:
        aic_results, aic_has_more = _search_aic(query, category, page)
        results.extend(aic_results)
        has_more = has_more or aic_has_more
    except MuseumAPIError:
        app.logger.warning("The Art Institute of Chicago public-art search failed.")
        catalog_failures += 1
        errors.append({
            "source": "Art Institute of Chicago",
            "message": "Art Institute search is temporarily unavailable.",
        })

    if catalog_failures == 2:
        return jsonify(error="Both art catalogs are unavailable.", errors=errors), 502
    return jsonify(results=results, errors=errors, has_more=has_more)


@app.get("/api/artworks/met/<int:object_id>")
def get_met_artwork(object_id: int):
    try:
        details = _request_met_object(object_id)
    except MuseumAPIError:
        app.logger.warning("The Met could not verify artwork %s.", object_id)
        return jsonify(error="The Met could not verify this artwork. Try again later."), 503
    if details.get("isPublicDomain") is not True:
        return jsonify(error="This artwork is not marked public domain by The Met."), 404
    image_url = _met_image_url(details.get("primaryImage"))
    if not image_url:
        return jsonify(error="This artwork does not have a supported public image."), 404
    try:
        image_data, extension, mimetype = _download_met_image(image_url)
    except MuseumAPIError as error:
        return jsonify(error=str(error)), 502
    safe_title = secure_filename(str(details.get("title") or "")) or "met-artwork"
    return send_file(
        BytesIO(image_data),
        mimetype=mimetype,
        as_attachment=True,
        download_name=f"{safe_title}.{extension}",
    )


class MuseumAPIError(RuntimeError):
    pass


def _museum_json(url: str, params: dict | None = None) -> dict:
    try:
        response = requests.get(
            url,
            params=params,
            headers=MUSEUM_HEADERS,
            timeout=(4, 12),
            allow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
    except (RequestException, ValueError) as error:
        raise MuseumAPIError("The museum service could not be reached.") from error
    if not isinstance(payload, dict):
        raise MuseumAPIError("The museum service returned invalid data.")
    return payload


def _request_met_object(object_id: int) -> dict:
    return _museum_json(
        f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{object_id}"
    )


@lru_cache(maxsize=512)
def _met_object_details(object_id: int) -> dict:
    return _request_met_object(object_id)


def _met_image_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.hostname != "images.metmuseum.org":
        return None
    return value


def _museum_search_term(query: str, category: str) -> str:
    category_term = ART_CATEGORIES.get(category, "")
    return " ".join(part for part in (category_term, query) if part).strip()


@lru_cache(maxsize=128)
def _search_met(query: str, category: str, page: int) -> tuple[list[dict], bool, str | None]:
    offset = (page - 1) * ART_SEARCH_LIMIT
    params = {
        "q": _museum_search_term(query, category),
        "hasImages": "true",
        "limit": ART_SEARCH_LIMIT,
        "offset": offset,
    }
    if category and not query:
        params["tags"] = "true"
    payload = _museum_json(MET_SEARCH_URL, params)
    object_ids = payload.get("objectIDs")
    if object_ids is None:
        object_ids = []
    if not isinstance(object_ids, list):
        raise MuseumAPIError("The Met returned invalid search results.")
    object_ids = [
        object_id for object_id in object_ids[:ART_SEARCH_LIMIT]
        if type(object_id) is int and object_id > 0
    ]
    details_by_id = {}
    failures = 0
    if object_ids:
        with ThreadPoolExecutor(max_workers=min(4, len(object_ids))) as executor:
            futures = {
                executor.submit(_met_object_details, object_id): object_id
                for object_id in object_ids
            }
            for future in as_completed(futures):
                try:
                    details_by_id[futures[future]] = future.result()
                except MuseumAPIError:
                    failures += 1

    results = []
    for object_id in object_ids:
        details = details_by_id.get(object_id, {})
        image_url = _met_image_url(details.get("primaryImage"))
        if details.get("isPublicDomain") is not True or not image_url:
            continue
        thumbnail = _met_image_url(details.get("primaryImageSmall")) or image_url
        detail_url = details.get("objectURL")
        if (
            not isinstance(detail_url, str)
            or urlparse(detail_url).scheme != "https"
            or urlparse(detail_url).hostname != "www.metmuseum.org"
        ):
            detail_url = f"https://www.metmuseum.org/art/collection/search/{object_id}"
        results.append({
            "provider": "met",
            "id": object_id,
            "title": str(details.get("title") or "Untitled"),
            "artist": str(details.get("artistDisplayName") or "Unknown artist"),
            "date": str(details.get("objectDate") or ""),
            "detail_url": detail_url,
            "thumbnail": thumbnail,
        })
    total = payload.get("total")
    has_more = type(total) is int and offset + len(object_ids) < total
    warning = "Some Met records could not be verified and were omitted." if failures else None
    return results, has_more, warning


@lru_cache(maxsize=128)
def _search_aic(query: str, category: str, page: int) -> tuple[list[dict], bool]:
    params = {
        "q": _museum_search_term(query, category),
        "limit": ART_SEARCH_LIMIT,
        "page": page,
        "fields": "id,title,artist_title,image_id,is_public_domain,date_display,thumbnail",
        "query[term][is_public_domain]": "true",
    }
    payload = _museum_json(AIC_SEARCH_URL, params)
    data = payload.get("data")
    if data is None:
        data = []
    if not isinstance(data, list):
        raise MuseumAPIError("The Art Institute returned invalid search results.")
    results = []
    for artwork in data:
        if not isinstance(artwork, dict) or artwork.get("is_public_domain") is not True:
            continue
        artwork_id = artwork.get("id")
        image_id = artwork.get("image_id")
        if not isinstance(artwork_id, int) or artwork_id <= 0 or not isinstance(image_id, str) or not image_id:
            continue
        thumbnail_data = artwork.get("thumbnail")
        thumbnail = thumbnail_data.get("lqip") if isinstance(thumbnail_data, dict) else None
        if not isinstance(thumbnail, str) or not thumbnail.startswith(
            ("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/gif;base64,")
        ) or len(thumbnail) > 64_000:
            thumbnail = None
        results.append({
            "provider": "aic",
            "id": artwork_id,
            "title": str(artwork.get("title") or "Untitled"),
            "artist": str(artwork.get("artist_title") or "Unknown artist"),
            "date": str(artwork.get("date_display") or ""),
            "detail_url": f"https://www.artic.edu/artworks/{artwork_id}",
            "thumbnail": thumbnail,
        })
    pagination = payload.get("pagination") or {}
    total_pages = pagination.get("total_pages") if isinstance(pagination, dict) else None
    has_more = type(total_pages) is int and page < total_pages
    return results, has_more


def _download_met_image(image_url: str) -> tuple[bytes, str, str]:
    try:
        with requests.get(
            image_url,
            headers={**MUSEUM_HEADERS, "Accept": "image/jpeg,image/png,image/webp"},
            timeout=(4, 15),
            stream=True,
            allow_redirects=False,
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type not in {"image/jpeg", "image/png", "image/webp"}:
                raise MuseumAPIError("The Met returned an unsupported image format.")
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_UPLOAD_FILE_SIZE:
                raise MuseumAPIError("The selected artwork exceeds the 20 MB image limit.")
            image_chunks = []
            total_size = 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                total_size += len(chunk)
                if total_size > MAX_UPLOAD_FILE_SIZE:
                    raise MuseumAPIError("The selected artwork exceeds the 20 MB image limit.")
                image_chunks.append(chunk)
    except MuseumAPIError:
        raise
    except (RequestException, ValueError) as error:
        raise MuseumAPIError("The Met artwork image could not be downloaded.") from error

    image_data = b"".join(image_chunks)
    try:
        image = _read_image(image_data)
    except ValueError as error:
        raise MuseumAPIError("The Met returned an invalid image.") from error
    formats = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"), "WEBP": ("webp", "image/webp")}
    if image.format not in formats:
        raise MuseumAPIError("The Met returned an unsupported image format.")
    extension, mimetype = formats[image.format]
    return image_data, extension, mimetype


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


def _frame_tv_image(image: Image.Image) -> Image.Image:
    image = ImageOps.exif_transpose(image)
    width, height = image.size
    if width <= height:
        raise ValueError("Frame TV images must be landscape (width greater than height).")

    if width * 9 > height * 16:
        crop_width = height * 16 / 9
        crop_left = (width - crop_width) / 2
        crop_box = (crop_left, 0, crop_left + crop_width, height)
        crop_height = height
    else:
        crop_height = width * 9 / 16
        crop_top = (height - crop_height) / 2
        crop_box = (0, crop_top, width, crop_top + crop_height)
        crop_width = width

    scale_factor = max(
        FRAME_TV_MIN_FACTOR,
        math.floor(min(crop_width / 16, crop_height / 9)),
    )
    output_size = (scale_factor * 16, scale_factor * 9)
    return image.crop(crop_box).resize(output_size, Image.Resampling.LANCZOS)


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

    download_extension: str | None = None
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
    elif operation == "frame_tv":
        image = _frame_tv_image(image)
        output_format = "jpeg"
        download_extension = "jpg"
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
    save_options = {"quality": 95 if operation == "frame_tv" else 90} if pil_format in ("JPEG", "WEBP") else {}
    try:
        image.save(output, format=pil_format, **save_options)
    except (OSError, ValueError):
        raise ValueError("The image could not be saved in that format.") from None
    return output.getvalue(), _download_name(filename, download_extension or output_format), mimetype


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
