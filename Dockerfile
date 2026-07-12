FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY fixtures ./fixtures
COPY config ./config
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh

RUN pip install --no-cache-dir -e .

ENV META_HOST=0.0.0.0
ENV META_PORT=8080
ENV META_DATA_DIR=/data
ENV META_CONFIG=/data/mcp.json
ENV META_REQUIRE_API_KEY=true

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')" || exit 1

ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["meta", "serve", "--host", "0.0.0.0", "--port", "8080"]
