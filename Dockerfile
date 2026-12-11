# The public page as a container: built from the committed results, served by Caddy on :8080 (the PNG figure is drawn by headless Chromium, as in CI), and
# connected to its public name by a Cloudflare tunnel when TUNNEL_TOKEN is set (deploy/railway/README.md).
# Only pyproject.toml, uv.lock, src/, results/ and checks/ enter the build (.dockerignore): no API key and
# no stored API response, which CoinGecko's terms do not allow republishing.

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS page
RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium fonts-liberation \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY results ./results
COPY checks ./checks
RUN uv sync --frozen --no-dev \
 && uv run --no-sync longtail site --out /site --repo-url https://github.com/mdlog/longtail-life-table \
 && if [ -f /site/figure.svg ]; then \
      h=$(grep -o 'height="[0-9.]*"' /site/figure.svg | head -1 | tr -dc '0-9.' | cut -d. -f1); \
      chromium --headless=new --no-sandbox --disable-gpu --hide-scrollbars --window-size=1200,"$h" \
        --screenshot=/site/figure.png file:///site/figure.svg; \
    fi

FROM cloudflare/cloudflared:2026.12.0 AS cloudflared

FROM caddy:2-alpine
COPY --from=cloudflared /usr/local/bin/cloudflared /usr/local/bin/cloudflared
COPY deploy/railway/Caddyfile /etc/caddy/Caddyfile
COPY deploy/railway/start.sh /usr/local/bin/start.sh
COPY --from=page /site /srv
EXPOSE 8080
CMD ["/bin/sh", "/usr/local/bin/start.sh"]
