FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py .

RUN useradd --create-home --shell /usr/sbin/nologin scraper
USER scraper

CMD ["python", "scrape_replays.py"]
