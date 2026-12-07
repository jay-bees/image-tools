import io
import unittest
import zipfile
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import _background_cutout, app


def png_bytes(mode="RGBA", color=(40, 120, 80, 255), size=(20, 20)):
    image = Image.new(mode, size, color)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def transparent_artwork_bytes():
    image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((5, 5, 26, 26), fill=(40, 120, 80, 255))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


class ImageToolTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()

    def post_image(self, operation, data, filename="art.png", **fields):
        form = {
            "operation": operation,
            **fields,
            "image": (io.BytesIO(data), filename),
        }
        return self.client.post("/api/convert", data=form, content_type="multipart/form-data")

    def post_outline(self, data, filename="art.png", **fields):
        options = {
            "dash_length": "12",
            "dash_gap": "8",
            "stroke_width": "6",
            "color": "#000000",
        }
        options.update(fields)
        return self.post_image(
            "dashed_outline",
            data,
            filename=filename,
            **options,
        )

    def post_background(self, data, filename="photo.png"):
        return self.client.post(
            "/api/background/remove",
            data={"image": (io.BytesIO(data), filename)},
            content_type="multipart/form-data",
        )

    def post_batch(self, operation, images, **fields):
        data = {"operation": operation, **fields}
        data["images"] = [(io.BytesIO(content), filename) for filename, content in images]
        data["relative_paths"] = [path for path, _content in images]
        response = self.client.post("/api/convert", data=data, content_type="multipart/form-data")
        self.addCleanup(response.close)
        return response

    def test_format_conversion_downloads_webp(self):
        response = self.post_image("format", png_bytes(), format="webp")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/webp")
        self.assertTrue(response.headers["Content-Disposition"].endswith("art.webp"))
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertEqual(result.format, "WEBP")

    def test_resize_preserves_aspect_ratio(self):
        response = self.post_image(
            "resize",
            png_bytes(size=(40, 20)),
            width="10",
            height="10",
            format="png",
        )
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertEqual(result.size, (10, 5))

    def test_transparent_png_is_vectorized(self):
        source = transparent_artwork_bytes()
        response = self.post_image("svg", source)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/svg+xml")
        self.assertIn(b"<svg", response.data)
        self.assertIn(b'fill="#287850"', response.data)

    def test_svg_tool_rejects_png_without_transparent_pixels(self):
        response = self.post_image("svg", png_bytes())
        self.assertEqual(response.status_code, 400)
        self.assertIn("transparent pixels", response.get_json()["error"])

    def test_svg_tool_rejects_non_png(self):
        image = Image.new("RGB", (4, 4), "red")
        stream = io.BytesIO()
        image.save(stream, format="JPEG")
        response = self.post_image("svg", stream.getvalue(), filename="art.jpg")
        self.assertEqual(response.status_code, 400)
        self.assertIn("PNG files only", response.get_json()["error"])

    def test_invalid_resize_dimensions_are_rejected(self):
        response = self.post_image("resize", png_bytes(), width="0", height="20")
        self.assertEqual(response.status_code, 400)

    def test_health_endpoint(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})

    def test_homepage_lists_the_tools(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"PNG to SVG", response.data)
        self.assertIn(b"Choose folder", response.data)
        self.assertIn(b"transparent raster", response.data)
        self.assertIn(b"Background remover", response.data)

    @patch("app._background_cutout")
    def test_background_removal_returns_transparent_png(self, remove_cutout):
        cutout = Image.new("RGBA", (20, 20), (40, 120, 80, 0))
        cutout.putpixel((10, 10), (40, 120, 80, 255))
        output = io.BytesIO()
        cutout.save(output, format="PNG")
        remove_cutout.return_value = output.getvalue()

        response = self.post_background(png_bytes())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.headers["Content-Disposition"].endswith("photo-background-removed.png"))
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.getpixel((0, 0))[3], 0)
            self.assertEqual(result.getpixel((10, 10))[3], 255)
        remove_cutout.assert_called_once()

    def test_background_removal_rejects_unsupported_images(self):
        response = self.post_background(b"not an image")
        self.assertEqual(response.status_code, 400)
        self.assertIn("supported image", response.get_json()["error"])

    def test_background_removal_requires_one_supported_photo(self):
        gif = Image.new("RGB", (4, 4), "red")
        stream = io.BytesIO()
        gif.save(stream, format="GIF")
        response = self.post_background(stream.getvalue(), filename="photo.gif")
        self.assertEqual(response.status_code, 400)
        self.assertIn("JPEG, PNG, or WebP", response.get_json()["error"])

        response = self.client.post(
            "/api/background/remove",
            data={
                "image": [
                    (io.BytesIO(png_bytes()), "first.png"),
                    (io.BytesIO(png_bytes()), "second.png"),
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("one image", response.get_json()["error"])

    def test_background_cutout_applies_the_local_model_mask(self):
        class FakeSession:
            def predict(self, image):
                mask = Image.new("L", image.size, 0)
                ImageDraw.Draw(mask).ellipse((16, 16, 48, 48), fill=255)
                return [mask]

        with patch("app._background_session", return_value=FakeSession()):
            with Image.open(io.BytesIO(png_bytes(size=(64, 64)))) as source:
                output = _background_cutout(source)

        with Image.open(io.BytesIO(output)) as result:
            self.assertEqual(result.format, "PNG")
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.getpixel((32, 32))[3], 255)
            self.assertEqual(result.getpixel((0, 0))[3], 0)


    def test_jpeg_flattens_transparency_to_white(self):
        response = self.post_image("format", transparent_artwork_bytes(), format="jpeg")
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertGreater(min(result.getpixel((0, 0))), 240)

    def test_dashed_outline_downloads_svg_for_transparent_png(self):
        response = self.post_outline(transparent_artwork_bytes())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/svg+xml")
        self.assertTrue(response.headers["Content-Disposition"].endswith("art-dashed-outline.svg"))
        self.assertIn(b'stroke-dasharray="12 8"', response.data)
        self.assertIn(b'stroke-linecap="round"', response.data)
        self.assertIn(b'stroke-width="6"', response.data)

    def test_dashed_outline_accepts_svg_input(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect x="5" y="5" width="22" height="22" fill="green"/></svg>'
        response = self.post_outline(svg, filename="art.svg")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'stroke-dasharray="12 8"', response.data)
        self.assertIn(b"<path", response.data)

    def test_dashed_outline_can_download_transparent_png(self):
        response = self.post_outline(
            transparent_artwork_bytes(),
            outline_format="png",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertEqual(result.format, "PNG")
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.getchannel("A").getextrema(), (0, 255))

    def test_dashed_outline_rejects_external_svg_references(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><image href="https://example.com/image.png" width="32" height="32"/></svg>'
        response = self.post_outline(svg, filename="art.svg")
        self.assertEqual(response.status_code, 400)
        self.assertIn("embedded images", response.get_json()["error"])

    def test_dashed_outline_rejects_invalid_style_values(self):
        response = self.post_outline(transparent_artwork_bytes(), dash_length="0")
        self.assertEqual(response.status_code, 400)

    def test_batch_conversion_returns_zip_with_folder_paths(self):
        response = self.post_batch(
            "format",
            [
                ("vacation/first.png", png_bytes()),
                ("vacation/second.png", png_bytes(color=(120, 40, 80, 255))),
            ],
            format="webp",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(
                archive.namelist(),
                ["vacation/first.webp", "vacation/second.webp"],
            )
            for name in archive.namelist():
                with Image.open(io.BytesIO(archive.read(name))) as result:
                    self.assertEqual(result.format, "WEBP")

    def test_single_file_selected_from_folder_is_zipped_with_folder_path(self):
        response = self.post_batch(
            "format",
            [("folder/one.png", png_bytes())],
            format="webp",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(archive.namelist(), ["folder/one.webp"])

    def test_batch_converts_dashed_outlines_to_png(self):
        response = self.post_batch(
            "dashed_outline",
            [
                ("logos/first.png", transparent_artwork_bytes()),
                ("logos/second.png", transparent_artwork_bytes()),
            ],
            outline_format="png",
            dash_length="12",
            dash_gap="8",
            stroke_width="6",
            color="#000000",
        )
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(archive.namelist(), [
                "logos/first-dashed-outline.png",
                "logos/second-dashed-outline.png",
            ])
            with Image.open(io.BytesIO(archive.read(archive.namelist()[0]))) as result:
                self.assertEqual(result.format, "PNG")
                self.assertEqual(result.mode, "RGBA")
                self.assertEqual(result.getchannel("A").getextrema(), (0, 255))

    def test_batch_rejects_bad_file_with_its_path(self):
        response = self.post_batch(
            "format",
            [("folder/bad.png", b"not an image"), ("folder/ok.png", png_bytes())],
            format="png",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("folder/bad.png", response.get_json()["error"])

    def test_batch_archive_sanitizes_paths_and_disambiguates_duplicates(self):
        response = self.post_batch(
            "format",
            [
                ("../same.png", png_bytes()),
                ("../../same.png", png_bytes(color=(120, 40, 80, 255))),
            ],
            format="png",
        )
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(archive.namelist(), ["same.png", "same (2).png"])


if __name__ == "__main__":
    unittest.main()
