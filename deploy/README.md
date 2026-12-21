# Deploy (netcup VPS + Cloudflare Tunnel)

No inbound port is opened on the server at all. `cloudflared` makes an
outbound-only connection to Cloudflare; Cloudflare terminates TLS and
proxies to it. `api`/`web` aren't published on the host, only reachable
inside the compose network.

## One-time setup on the server

1. Install Docker + the Compose plugin (netcup's Debian/Ubuntu images:
   `curl -fsSL https://get.docker.com | sh`, Compose v2 ships with it).
2. `git clone` this repo (or `rsync` it) to the server, e.g. `/opt/winefeed/app`.
3. Create the runtime data directory **outside** the repo checkout:
   `mkdir -p /opt/winefeed/data`
4. Copy the current price DB there:
   `wine_auction_prices.sqlite` -> `/opt/winefeed/data/wine_auction_prices.sqlite`
   (same file you already sync to/from the Samsung disk per `AGENTS.md`
   -- this is just another copy destination, same workflow).
   `app_auth.sqlite` does NOT need to be copied -- it self-creates its
   schema on first connect (`auth_db.py`'s `CREATE TABLE IF NOT EXISTS`).
5. In the Cloudflare Zero Trust dashboard: Networks -> Tunnels -> Create
   a tunnel -> Docker install method. Copy the token it shows. Add a
   Public Hostname for the tunnel pointing at `http://web:80` (service
   type HTTP), using the domain/subdomain you want to go live on.
6. `cp .env.example .env`, fill in `CORS_ORIGINS` (the exact hostname
   from step 5, with `https://`), `JWT_SECRET` and `INGEST_TRIGGER_TOKEN`
   (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"` for
   each), `CLOUDFLARE_TUNNEL_TOKEN` (from step 5), `DATA_DIR=/opt/winefeed/data`.

## Bring it up

```
docker compose up -d --build
```

Check: `docker compose logs -f api web cloudflared`. The site should be
reachable at the hostname from step 5 within a minute or two (Cloudflare
needs to propagate the tunnel route).

## Redeploying after a new merge

```
git pull
docker compose up -d --build
```

The `api`/`web` images rebuild; `cloudflared` doesn't need to.

## Updating the price DB (existing Samsung-disk workflow, AGENTS.md)

After the usual `rsync` back to the Samsung disk, also copy the fresh
`wine_auction_prices.sqlite` to `/opt/winefeed/data/` on the server and
`docker compose restart api` (it's opened read-only, `mode=ro`, but a
new file needs a fresh `sqlite3.connect` to be picked up).

## Known gaps, not blocking this first deploy

- `auth_db.py`'s mutable app DB (users/sessions/catalog_scans/...) is
  still SQLite-on-a-bind-mount, not the already-paid-for Supabase
  Postgres. Fine for an initial single-admin/small-user launch; a
  Postgres migration is the right next step once there's real
  concurrent write traffic, not a blocker for going live today.
- No automated CI/CD deploy step yet -- `git pull` + `docker compose up
  -d --build` is a manual SSH step for now.
