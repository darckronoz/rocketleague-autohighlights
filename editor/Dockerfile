# Debian 12: the release Playwright's --with-deps installs Chromium's libraries and fonts for.
FROM python:3.13-slim-bookworm

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# libatomic1: Playwright's bundled Node needs it.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends ffmpeg libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=bind,from=common,target=/tmp/common,rw \
    pip install --no-cache-dir -r requirements.txt /tmp/common \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

COPY *.py .
COPY overlays overlays

RUN useradd --create-home --shell /usr/sbin/nologin editor
USER editor

CMD ["python", "edit_video.py"]
