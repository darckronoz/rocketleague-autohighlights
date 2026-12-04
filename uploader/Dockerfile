FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=bind,from=common,target=/tmp/common,rw \
    pip install --no-cache-dir -r requirements.txt /tmp/common

COPY *.py thumbnail.png ./

RUN useradd --create-home --shell /usr/sbin/nologin uploader
USER uploader

CMD ["python", "upload_video.py"]
