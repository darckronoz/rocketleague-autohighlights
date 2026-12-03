FROM python:3.13-slim

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=bind,from=common,target=/tmp/common,rw \
    pip install --no-cache-dir -r requirements.txt /tmp/common

COPY *.py .

RUN useradd --create-home --shell /usr/sbin/nologin editor
USER editor

CMD ["python", "edit_video.py"]
