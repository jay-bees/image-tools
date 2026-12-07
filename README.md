# Pixelwork image tools

A Docker-ready web app for image conversion and vectorization. Uploaded images are processed by the server running this app and returned as downloads; no external image-processing service is used.

## Tools

- **Convert format:** PNG, JPEG, and WebP output.
- **Resize image:** Fit an image within a maximum width and height while preserving its aspect ratio.
- **Transparent PNG to SVG:** Vectorize transparent PNG artwork with VTracer. This creates vector paths; it does not embed the original PNG in an SVG wrapper.
- **Dashed outline:** Extract the silhouette from a transparent PNG or vector SVG and export a dashed SVG or transparent PNG. Dash length, gap, color, and width can be adjusted.

All tools support multiple files and folder uploads. Batch results are delivered as one ZIP, with folder paths retained. Uploads are limited to 100 files, 20 MB per file, and 200 MB per batch; generated batch output is capped at 500 MB. Images are limited to 40 million pixels. Outline extraction rasterizes artwork at up to 2,048 pixels per side; PNG outline exports are capped at 4,096 pixels on the longest side and 16 million pixels total. SVG outline inputs with external references, embedded images, or active content are rejected.

JPEG output flattens transparent areas onto white.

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
docker run --rm -p 8000:8000 pixelwork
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

Processing runs inside the server/container. Do not expose this service publicly without adding appropriate authentication, TLS termination, and deployment-level rate limiting.
