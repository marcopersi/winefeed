# Deploy (netcup VPS + Cloudflare Tunnel)

No inbound port is opened on the server at all. `cloudflared` makes an
outbound-only connection to Cloudflare; Cloudflare terminates TLS and
proxies to it. `api`/`web` aren't published on the host, only reachable
inside the compose network.

## One-time setup on the server

1. Install Docker + the Compose plugin (netcup's Debian/Ubuntu images:
   `curl -fsSL https://get.docker.com | sh`, Compose v2 ships with it).
2. `git clone` this repo (or `rsync` it) to the server, e.g. `/opt/winefeed`.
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
git checkout master && git pull
docker compose up -d --build
```

`git checkout master` matters after a tagged release deploy (see below)
left the server on a detached `HEAD` -- skip it if you're already on
`master`. The `api`/`web` images rebuild; `cloudflared` doesn't need to.

**One-time exception:** the first redeploy after the `internal` network
gained a fixed subnet/static IPs (client-IP-forwarding trust between
`cloudflared` -> `web` -> `api`, see deploy/Caddyfile and
deploy/Dockerfile.api) needs `docker compose down` once before `up -d
--build` -- Compose won't change an already-running network's subnet
in place. Pick a different `internal.ipam.config` subnet in
docker-compose.yml first if `172.28.0.0/24` happens to collide with
another Docker network already on that host.

## Updating the price DB (existing Samsung-disk workflow, AGENTS.md)

After the usual `rsync` back to the Samsung disk, also copy the fresh
`wine_auction_prices.sqlite` to `/opt/winefeed/data/` on the server and
`docker compose restart api` (it's opened read-only, `mode=ro`, but a
new file needs a fresh `sqlite3.connect` to be picked up).

## Releasing (automated prod deploy)

`.github/workflows/deploy-prod.yml` triggers on any pushed tag matching
`v*` and deploys that tag to the netcup VPS over SSH (`git fetch --tags`
+ `git checkout <tag>` + `docker compose up -d --build` in `/opt/winefeed`),
then smoke-tests `/v1/stats` (retries for up to ~2.5 minutes, since the
tunnel + container start can take a moment) -- not `/v1/openapi.json`,
which 404s unless `API_DOCS_ENABLED=true` (prod's own `.env` doesn't set
it), and not a public `https://finewineprice.com/...` curl either
(v1.0.0/v1.0.1, 2026-12-26): Cloudflare's own ASN-filter WAF rule
challenges hosting-ASN traffic, which GitHub Actions runners are, so a
plain curl from the runner gets 403 regardless of endpoint even against
a healthy deploy. The smoke test instead curls `http://localhost/v1/stats`
*inside* the `web` container over the same SSH connection the deploy
step uses -- verifies real app health without depending on Cloudflare's
own edge security posture.

To cut a release:

```
git tag vX.Y.Z
git push --tags
```

Watch it in the Actions tab ("Deploy Prod"). If the smoke test fails, the
server is left on the new tag's containers (no auto-rollback) -- check
`docker compose logs -f api web cloudflared` on the server and fix forward,
or `git checkout <previous-tag> && docker compose up -d --build` to revert.

Required repo secrets: `WINEFEED_DEPLOY_SSH_KEY` (private half of a
winefeed-exclusive ed25519 key -- deliberately not shared with any other
project's deploy key), `WINEFEED_DEPLOY_HOST`, `WINEFEED_DEPLOY_USER`.

## Known gaps, not blocking this first deploy

- `auth_db.py`'s mutable app DB (users/sessions/catalog_scans/...) is
  still SQLite-on-a-bind-mount, not the already-paid-for Supabase
  Postgres. Fine for an initial single-admin/small-user launch; a
  Postgres migration is the right next step once there's real
  concurrent write traffic, not a blocker for going live today.
