import io
import unittest
import zipfile
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import MuseumAPIError, _background_cutout, _search_cma, _search_commons, _search_met, app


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
        self.assertIn(b"Frame TV", response.data)
        self.assertIn(b"Browse free public-domain art", response.data)
        self.assertIn(b"Wikimedia Commons", response.data)
        self.assertNotIn(b"Art Institute of Chicago", response.data)

    def test_art_search_requires_query_or_category(self):
        response = self.client.get("/api/art/search")
        self.assertEqual(response.status_code, 400)
        self.assertIn("search term or choose a category", response.get_json()["error"])

    def test_met_search_only_returns_verified_public_domain_images(self):
        details = {
            101: {
                "isPublicDomain": True,
                "primaryImage": "https://images.metmuseum.org/example.jpg",
                "primaryImageSmall": "https://images.metmuseum.org/example-small.jpg",
                "title": "Public work",
                "artistDisplayName": "Artist",
                "objectDate": "1900",
            },
            102: {
                "isPublicDomain": True,
                "primaryImage": "https://example.com/not-a-museum-image.jpg",
                "title": "Untrusted image URL",
            },
            103: {
                "isPublicDomain": False,
                "primaryImage": "https://images.metmuseum.org/private.jpg",
                "title": "Not public domain",
            },
        }
        with patch("app._museum_json", return_value={"objectIDs": [101, 102, 103], "total": 3}) as search, patch(
            "app._met_object_details",
            side_effect=lambda object_id: details[object_id],
        ):
            results, has_more, warning = _search_met("", "christmas", 1)

        self.assertEqual([item["id"] for item in results], [101])
        self.assertEqual(results[0]["thumbnail"], "https://images.metmuseum.org/example-small.jpg")
        self.assertFalse(has_more)
        self.assertIsNone(warning)
        self.assertEqual(search.call_args.args[0], "https://collectionapi.metmuseum.org/public/collection/v1.1/search")
        self.assertEqual(search.call_args.args[1]["tags"], "true")

    def test_cma_search_filters_cc0_and_supported_images(self):
        payload = {
            "data": [
                {
                    "id": 201,
                    "title": "CC0 work",
                    "share_license_status": "CC0",
                    "accession_number": "201.4",
                    "creation_date": "1910",
                    "creators": [{"description": "Artist"}],
                    "url": "https://clevelandart.org/art/201.4",
                    "images": {
                        "web": {"url": "https://openaccess-cdn.clevelandart.org/201.4/web.jpg"},
                        "print": {"url": "https://openaccess-cdn.clevelandart.org/201.4/print.jpg"},
                    },
                },
                {
                    "id": 202,
                    "share_license_status": "Copyrighted",
                    "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/202/web.jpg"}},
                },
                {
                    "id": 203,
                    "share_license_status": "CC0",
                    "images": {"web": {"url": "https://example.com/image.jpg"}},
                },
            ],
            "info": {"total": 3},
        }
        with patch("app._museum_json", return_value=payload) as search:
            results, has_more, warning = _search_cma("winter", "", 1)

        self.assertEqual([item["id"] for item in results], [201])
        self.assertEqual(results[0]["thumbnail"], "https://openaccess-cdn.clevelandart.org/201.4/web.jpg")
        self.assertFalse(has_more)
        self.assertIsNone(warning)
        self.assertEqual(search.call_args.args[0], "https://openaccess-api.clevelandart.org/api/artworks/")
        self.assertEqual(search.call_args.args[1]["cc0"], 1)

    def test_commons_search_filters_license_and_supported_file_types(self):
        payload = {
            "query": {
                "pages": [
                    {
                        "pageid": 301,
                        "title": "File:Open_painting.jpg",
                        "imageinfo": [{
                            "mime": "image/jpeg",
                            "url": "https://upload.wikimedia.org/commons/open.jpg",
                            "thumburl": "https://thumb.wikimedia.org/commons/open.jpg",
                            "extmetadata": {
                                "LicenseShortName": {"value": "Public domain"},
                                "Artist": {"value": "<b>Artist</b>"},
                                "Restrictions": {"value": ""},
                            },
                        }],
                    },
                    {
                        "pageid": 302,
                        "title": "File:Restricted.jpg",
                        "imageinfo": [{
                            "mime": "image/jpeg",
                            "url": "https://upload.wikimedia.org/commons/restricted.jpg",
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC BY-SA 4.0"},
                                "Restrictions": {"value": ""},
                            },
                        }],
                    },
                    {
                        "pageid": 303,
                        "title": "File:Vector.svg",
                        "imageinfo": [{
                            "mime": "image/svg+xml",
                            "url": "https://upload.wikimedia.org/commons/vector.svg",
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC0"},
                                "Restrictions": {"value": ""},
                            },
                        }],
                    },
                    {
                        "pageid": 304,
                        "title": "File:CC0_painting.png",
                        "imageinfo": [{
                            "mime": "image/png",
                            "url": "https://upload.wikimedia.org/commons/cc0.png",
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC0"},
                                "Restrictions": {"value": ""},
                            },
                        }],
                    },
                ]
            },
            "continue": {"gsroffset": 20},
        }
        with patch("app._museum_json", return_value=payload) as search:
            results, has_more, warning = _search_commons("winter", "", 1)

        self.assertEqual([item["id"] for item in results], [301, 304])
        self.assertEqual(results[0]["license"], "Public domain")
        self.assertEqual(results[0]["artist"], "Artist")
        self.assertEqual(results[1]["license"], "CC0")
        self.assertTrue(has_more)
        self.assertIsNone(warning)
        self.assertEqual(search.call_args.args[0], "https://commons.wikimedia.org/w/api.php")
        self.assertEqual(search.call_args.args[1]["gsroffset"], 0)

    def test_art_search_returns_partial_results_with_source_error(self):
        with patch(
            "app._search_met",
            return_value=([{"provider": "met", "id": 101}], False, None),
        ), patch(
            "app._search_cma",
            return_value=([{"provider": "cma", "id": 201}], False, None),
        ), patch("app._search_commons", side_effect=MuseumAPIError):
            response = self.client.get("/api/art/search?category=christmas")

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.get_json()["results"]], [101, 201])
        self.assertEqual(response.get_json()["errors"][0]["source"], "Wikimedia Commons")

    def test_art_search_combines_all_supported_sources(self):
        with patch("app._search_met", return_value=([{"provider": "met", "id": 101}], False, None)), patch(
            "app._search_cma",
            return_value=([{"provider": "cma", "id": 201}], False, None),
        ), patch(
            "app._search_commons",
            return_value=([{"provider": "commons", "id": 301}], False, None),
        ):
            response = self.client.get("/api/art/search?q=landscape")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["provider"] for item in response.get_json()["results"]],
            ["met", "cma", "commons"],
        )
        self.assertEqual(response.get_json()["errors"], [])

    def test_met_artwork_route_rejects_non_public_domain_object(self):
        with patch("app._request_met_object", return_value={"isPublicDomain": False}) as lookup, patch(
            "app._download_artwork_image"
        ) as download:
            response = self.client.get("/api/artworks/met/101")

        self.assertEqual(response.status_code, 404)
        self.assertIn("not marked public domain", response.get_json()["error"])
        lookup.assert_called_once_with(101)
        download.assert_not_called()

    def test_met_artwork_route_downloads_reverified_public_domain_image(self):
        with patch(
            "app._request_met_object",
            return_value={
                "isPublicDomain": True,
                "primaryImage": "https://images.metmuseum.org/public.jpg",
                "title": "Public Artwork",
            },
        ), patch("app._download_artwork_image", return_value=(png_bytes(), "png", "image/png")) as download:
            response = self.client.get("/api/artworks/met/101")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.headers["Content-Disposition"].endswith("Public_Artwork.png"))
        download.assert_called_once_with("https://images.metmuseum.org/public.jpg", "The Met")

    def test_cma_artwork_route_downloads_only_reverified_cc0_work(self):
        with patch(
            "app._request_cma_artwork",
            return_value={
                "share_license_status": "CC0",
                "images": {"print": {"url": "https://openaccess-cdn.clevelandart.org/201.4/print.jpg"}},
                "title": "Cleveland Open Art",
            },
        ), patch("app._download_artwork_image", return_value=(png_bytes(), "png", "image/png")) as download:
            response = self.client.get("/api/artworks/cma/201")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.headers["Content-Disposition"].endswith("Cleveland_Open_Art.png"))
        download.assert_called_once_with(
            "https://openaccess-cdn.clevelandart.org/201.4/print.jpg",
            "Cleveland Museum of Art",
        )

    def test_commons_artwork_route_downloads_only_reverified_public_domain_file(self):
        with patch(
            "app._request_commons_artwork",
            return_value={
                "license": "Public domain",
                "image_url": "https://thumb.wikimedia.org/commons/open.jpg",
                "title": "Commons Open Art",
            },
        ), patch("app._download_artwork_image", return_value=(png_bytes(), "png", "image/png")) as download:
            response = self.client.get("/api/artworks/commons/301")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.headers["Content-Disposition"].endswith("Commons_Open_Art.png"))
        download.assert_called_once_with(
            "https://thumb.wikimedia.org/commons/open.jpg",
            "Wikimedia Commons",
        )

    def test_artwork_routes_reject_nonfree_cma_and_commons_records(self):
        with patch(
            "app._request_cma_artwork",
            return_value={"share_license_status": "Copyrighted"},
        ), patch(
            "app._request_commons_artwork",
            return_value={"license": None},
        ), patch("app._download_artwork_image") as download:
            cma_response = self.client.get("/api/artworks/cma/201")
            commons_response = self.client.get("/api/artworks/commons/301")

        self.assertEqual(cma_response.status_code, 404)
        self.assertEqual(commons_response.status_code, 404)
        download.assert_not_called()

    def test_frame_tv_preserves_compliant_dimensions_as_jpeg(self):
        for size in ((3488, 1962), (3504, 1971), (3840, 2160)):
            with self.subTest(size=size):
                response = self.post_image(
                    "frame_tv",
                    png_bytes(size=size),
                    filename="art.png",
                    format="png",
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "image/jpeg")
                self.assertTrue(response.headers["Content-Disposition"].endswith("art.jpg"))
                with Image.open(io.BytesIO(response.data)) as result:
                    self.assertEqual(result.format, "JPEG")
                    self.assertEqual(result.size, size)
                    self.assertEqual(result.width // 16, result.height // 9)

    def test_frame_tv_center_crops_and_upscales_to_minimum_dimensions(self):
        source = Image.new("RGB", (100, 80), "#d02020")
        draw = ImageDraw.Draw(source)
        draw.rectangle((0, 0, 99, 10), fill="#2040d0")
        draw.rectangle((0, 69, 99, 79), fill="#20d040")
        stream = io.BytesIO()
        source.save(stream, format="PNG")

        response = self.post_image(
            "frame_tv",
            stream.getvalue(),
            filename="small.png",
        )

        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertEqual(result.size, (3472, 1953))
            self.assertEqual(result.width // 16, result.height // 9)
            top_edge = result.convert("RGB").getpixel((1000, 0))
            self.assertGreater(top_edge[0], 150)
            self.assertLess(top_edge[2], 80)

    def test_frame_tv_corrects_3840_by_2161_to_exact_4k_ratio(self):
        response = self.post_image(
            "frame_tv",
            png_bytes(size=(3840, 2161)),
            filename="near-4k.png",
        )
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.data)) as result:
            self.assertEqual(result.size, (3840, 2160))
            self.assertEqual(result.width // 16, result.height // 9)

    def test_frame_tv_rejects_portrait_images(self):
        response = self.post_image(
            "frame_tv",
            png_bytes(size=(20, 40)),
            filename="portrait.png",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("landscape", response.get_json()["error"])

    def test_frame_tv_batch_downloads_jpg_files_in_a_zip(self):
        response = self.post_batch(
            "frame_tv",
            [
                ("art/first.png", png_bytes(size=(100, 80))),
                ("art/second.png", png_bytes(color=(120, 40, 80, 255), size=(100, 80))),
            ],
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(archive.namelist(), ["art/first.jpg", "art/second.jpg"])
            with Image.open(io.BytesIO(archive.read("art/first.jpg"))) as result:
                self.assertEqual(result.format, "JPEG")
                self.assertEqual(result.size, (3472, 1953))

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
