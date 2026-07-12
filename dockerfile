# scdl 3.x requires Python 3.10+
FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/output /app/data

# Mount these to keep music and app data (artists, history, auth token) outside the container
VOLUME ["/app/output", "/app/data"]

EXPOSE 8080

CMD ["python", "scdlpage.py"]
