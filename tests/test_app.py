import io
import unittest

from PIL import Image, ImageDraw

from app import app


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

    def test_dashed_outline_rejects_external_svg_references(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><image href="https://example.com/image.png" width="32" height="32"/></svg>'
        response = self.post_outline(svg, filename="art.svg")
        self.assertEqual(response.status_code, 400)
        self.assertIn("embedded images", response.get_json()["error"])

    def test_dashed_outline_rejects_invalid_style_values(self):
        response = self.post_outline(transparent_artwork_bytes(), dash_length="0")
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
