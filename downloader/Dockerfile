FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=bind,from=common,target=/tmp/common,rw \
    pip install --no-cache-dir -r requirements.txt /tmp/common

COPY *.py .

RUN useradd --create-home --shell /usr/sbin/nologin downloader
USER downloader

CMD ["python", "download_replay.py"]
