# Pixelwork image tools

A Docker-ready web app for image conversion, vectorization, and background removal. User uploads are processed by this app's server and browser. The Frame TV art browser contacts public museum catalog APIs.

## Tools

- **Convert format:** PNG, JPEG, and WebP output.
- **Resize image:** Fit an image within a maximum width and height while preserving its aspect ratio.
- **Frame TV:** Center-crop landscape photos to 16:9 and export JPEGs with width = 16 × n and height = 9 × n. Output is at least 3,472 × 1,953 pixels; small sources are upscaled and larger sources use the largest compliant dimensions they can support. Multiple files and folders export together in a ZIP.
- **Frame TV art browser:** Search The Met, the Cleveland Museum of Art, and Wikimedia Commons by theme or free text. Only works marked public domain or CC0 are shown, and selected images can be added directly to the Frame TV export.
- **Transparent PNG to SVG:** Vectorize transparent PNG artwork with VTracer. This creates vector paths; it does not embed the original PNG in an SVG wrapper.
- **Dashed outline:** Extract the silhouette from a transparent PNG or vector SVG and preview a dashed SVG while adjusting dash length, gap, color, and width. Export as SVG or transparent PNG; batches apply the same settings to each file.
- **Background remover:** Create a transparent PNG cutout from a JPEG, PNG, or WebP photo. A restore brush lets you paint original pixels back into areas that should remain visible. This interactive tool processes one photo at a time; the cutout is generated on the server and brush edits/download happen in your browser.

All tools except the interactive background remover support multiple files and folder uploads. Batch results are delivered as one ZIP, with folder paths retained. Uploads are limited to 100 files, 20 MB per file, and 200 MB per batch; generated batch output is capped at 500 MB. Images are limited to 40 million pixels. Outline extraction rasterizes artwork at up to 2,048 pixels per side; PNG outline exports are capped at 4,096 pixels on the longest side and 16 million pixels total. SVG outline inputs with external references, embedded images, or active content are rejected.

JPEG output flattens transparent areas onto white.

The background remover uses the CPU-based U2Net model. The first removal downloads the model from the rembg GitHub release, so the server needs internet access on first use. Docker Compose stores the downloaded model in the `background-models` named volume so it is reused after container restarts and rebuilds. The model is not bundled in the Docker image.

The art browser sends search terms to The Met, the Cleveland Museum of Art, and Wikimedia Commons APIs. Results are filtered to records the Met marks public domain, Cleveland items with `share_license_status=CC0`, and Commons files marked `Public domain` or `CC0` without restrictions. Rights are checked again before an image is fetched. The Met and Wikimedia Commons images are fetched directly; Cleveland images come from its Open Access API.

## Run with Docker Compose

```sh
docker compose up --build -d
```

Open [http://localhost:8000](http://localhost:8000). The container exposes a `/health` endpoint for health checks.

Stop the service with:

```sh
docker compose down
```

## Run with Docker

```sh
docker build -t pixelwork .
docker run --rm -p 8000:8000 -v pixelwork-models:/models/u2net pixelwork
```

## Run locally

Python 3.12 is recommended.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
gunicorn --bind 0.0.0.0:8000 app:app
```

## Tests

```sh
python -m unittest discover -s tests
```

## Privacy and deployment

Image inference and conversion run inside the server/container. The background remover's restore brush and final PNG download run in the user's browser. User-uploaded images are not sent to the art catalogs; searches and selected public-domain artwork retrieval do contact those providers. Do not expose this service publicly without adding appropriate authentication, TLS termination, and deployment-level rate limiting.
