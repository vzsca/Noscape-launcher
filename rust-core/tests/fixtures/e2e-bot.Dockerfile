FROM python:3.12-alpine
WORKDIR /app
ARG BOT_VERSION=0.1.1
ENV BOT_VERSION=${BOT_VERSION}
COPY server.py /app/server.py
HEALTHCHECK --interval=1s --timeout=2s --start-period=1s --retries=10 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=1)"
CMD ["python", "-u", "/app/server.py"]
