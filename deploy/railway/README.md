# The page on Railway, behind a Cloudflare tunnel

`https://longtail.mdloglabs.org` is served by one Railway service built from the `Dockerfile` at the root of
this repo. GitHub Pages stays as it was; both are built from the same committed files.

- **Build.** The image builds the page from `results/` and `checks/` with `longtail site`, as the GitHub
  workflow does, and draws `figure.png` with headless Chromium. `.dockerignore` lets in only `pyproject.toml`,
  `uv.lock`, `src/`, `results/`, `checks/` and this folder, so no API key and no stored API response can
  reach the image.
- **Serve.** Caddy serves the page on `:8080` inside the container (`Caddyfile`).
- **Publish.** `start.sh` also runs `cloudflared` when the service variable `TUNNEL_TOKEN` is set. The tunnel
  is managed in the Cloudflare dashboard of the account that holds `mdloglabs.org` (Zero Trust → Networks →
  Tunnels), with one published route: `longtail.mdloglabs.org` → `http://localhost:8080`. The service has no
  Railway domain; the tunnel is its only way in.
- **Updates.** The service deploys `main` from GitHub, so each daily run's push rebuilds the page.
- If Caddy or cloudflared stops, the container exits and Railway restarts it.

Run it locally:

```bash
docker build -t longtail-page .
docker run --rm -p 127.0.0.1:8080:8080 longtail-page          # serve only
docker run --rm -e TUNNEL_TOKEN=... longtail-page              # also connect the tunnel
```
