# Deploying Atlas at a path on your site

This puts Atlas at `https://purushottamnardewad.com/atlas` without changing the rest of the
site. Swap in your own domain if it's different.

```
visitor -> purushottamnardewad.com/atlas/...
             |  Cloudflare Worker on /atlas and /atlas/*
             |  adds X-Atlas-Proxy (secret) and X-Atlas-Visitor (visitor's IP)
             v
           atlas-origin.purushottamnardewad.com  (Cloudflare Tunnel)
             v
           your server: atlas serve on 127.0.0.1:8000
```

The server never opens a port. The tunnel connects out to Cloudflare. The tunnel's hostname
is public. Atlas refuses any request without the secret. Visitors can't get around the
Worker or the demo limits. When the server is down, the Worker shows an offline page in
place of Cloudflare's error.

## What you need

- The domain on Cloudflare (it already is)
- A machine that stays on, with Docker, Python 3.12, uv, Node 22 and git. 2 GB of RAM is
  enough for the embedding model. A Mac works too. See
  [Running it from a Mac](#running-it-from-a-mac)
- The Anthropic key from a separate workspace with a monthly spend limit

## 1. Set up Atlas on the server

Follow the install steps in [docs/reference.md](../docs/reference.md#install), then index the repos you want
to show. Build the UI for the `/atlas` path:

```bash
make web BASE=/atlas/ SITE=https://purushottamnardewad.com/atlas/
```

`SITE` is the page's full address. Link previews in LinkedIn, Slack and the like need it
to show the picture. Without it a shared link shows only the title and description.

Make a secret:

```bash
openssl rand -hex 32
```

Put this in `.env` on the server:

```
ANTHROPIC_API_KEY=<key from the demo workspace>
ATLAS_ANSWER_MODEL=claude-sonnet-5-5
ATLAS_DEMO=true
ATLAS_DAILY_BUDGET=1.0
ATLAS_BASE_PATH=/atlas
ATLAS_PROXY_SECRET=<the secret>
ATLAS_CLIENT_IP_HEADER=X-Atlas-Visitor
```

Use `X-Atlas-Visitor`, not `CF-Connecting-IP`. The Worker's own request to the tunnel may
carry the Worker's address in `CF-Connecting-IP`. The Worker copies the visitor's real
address into `X-Atlas-Visitor`. Only the Worker can reach the server.

Start it with `make up`, `make migrate` and `make serve`. It listens on 127.0.0.1:8000.
The database only listens on 127.0.0.1 too.

## 2. Create the tunnel

Install `cloudflared` on the server ([Cloudflare's install
page](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)),
then:

```bash
cloudflared tunnel login
cloudflared tunnel create atlas
cloudflared tunnel route dns atlas atlas-origin.purushottamnardewad.com
```

Copy [cloudflare/tunnel.yml](cloudflare/tunnel.yml) to `~/.cloudflared/config.yml` and fill
in the tunnel id and credentials path that `tunnel create` printed. Then:

```bash
cloudflared tunnel run atlas
```

To keep it running after a reboot, install it as a service with
`sudo cloudflared service install`.

Check it from your laptop. Without the secret you should get a 403:

```bash
curl -i https://atlas-origin.purushottamnardewad.com/atlas/repos
curl -i -H "X-Atlas-Proxy: <the secret>" https://atlas-origin.purushottamnardewad.com/atlas/repos
```

## 3. Deploy the Worker

From `deploy/cloudflare/`:

```bash
npx wrangler login
npx wrangler secret put PROXY_SECRET     # paste the same secret
npx wrangler deploy
```

[wrangler.toml](cloudflare/wrangler.toml) sets the routes `purushottamnardewad.com/atlas`
and `purushottamnardewad.com/atlas/*`. It also sets `ORIGIN` to the tunnel hostname. Change them
there if your names differ.

Open `https://purushottamnardewad.com/atlas`. It redirects to `/atlas/` and loads the page.

If the tunnel or the server is down, the Worker answers with a short offline page. The
page's own requests get the same message as JSON. Errors from Atlas itself pass through
as they are.

## 4. Turn on Turnstile

Turnstile is Cloudflare's free check that a visitor is a person. With it on, a question
that calls the model and a repo add each need a fresh token. Saved answers stay free and
need none. Most visitors never see it. Cloudflare shows a box to click only when
something looks off.

1. In the Cloudflare dashboard open **Turnstile** and add a widget. Name it Atlas, add
   your domain as a hostname and pick **Managed**.
2. Add both keys to the server's settings:

   ```
   ATLAS_TURNSTILE_SITE_KEY=<site key>
   ATLAS_TURNSTILE_SECRET=<secret key>
   ```

3. Restart Atlas. `/atlas/limits` now shows the site key and the page starts using it.

The secret stays on the server. If it leaks, rotate it in the dashboard and update it here.

## 5. Link it from your portfolio

Point the project card at `https://purushottamnardewad.com/atlas/`.

## 6. Get an email when it goes down

`https://purushottamnardewad.com/atlas/health` is free to check. It never calls the model.
It says `"database":"ok"` while everything works. When the database is down it says
`"unreachable"` instead. When the server or tunnel is down the Worker serves the offline
page. Either way that text goes missing. That's what the monitor watches for.

1. Sign up at [UptimeRobot](https://uptimerobot.com). The free plan is enough.
2. Add a monitor of type **Keyword**:
   - URL: `https://purushottamnardewad.com/atlas/health`
   - Keyword: `"database":"ok"` with the quotes
   - Start incident when the keyword does not exist
   - Interval: 5 minutes, with your email ticked
3. Test it. Stop Atlas (`~/atlas-live/stop.sh` on a Mac) and wait for the down email.
   Start it again and wait for the up email.

## Running it from a Mac

A Mac that stays on can be the server. Know two things first:

- The site is down whenever the Mac sleeps or is off. Closing the lid puts it to sleep.
- macOS doesn't let login items read Downloads, Desktop or Documents. Keep the live copy
  somewhere else.

Serve the site from its own copy of Atlas with its own database. Then nothing you try in
your working copy reaches visitors.

1. Clone Atlas into `~/atlas-live/app` and set it up there:

   ```bash
   mkdir -p ~/atlas-live
   git clone https://github.com/Purushottamnardewad/atlas.git ~/atlas-live/app
   cd ~/atlas-live/app
   uv sync --extra local
   (cd web && npm ci) && make web BASE=/atlas/ SITE=https://purushottamnardewad.com/atlas/
   cp deploy/mac/*.sh ~/atlas-live/
   ```

   Put `ANTHROPIC_API_KEY` in `~/atlas-live/app/.env`.

2. Put the other settings in `~/atlas-live/live.env`. They override `.env`. `update.sh`
   reads `ATLAS_SITE_URL` for link previews. The last three give the live copy its own
   database on port 5434:

   ```
   ATLAS_ANSWER_MODEL=claude-sonnet-5-5
   ATLAS_DEMO=true
   ATLAS_DAILY_BUDGET=1.0
   ATLAS_BASE_PATH=/atlas
   ATLAS_PROXY_SECRET=<the secret>
   ATLAS_CLIENT_IP_HEADER=X-Atlas-Visitor
   ATLAS_SITE_URL=https://purushottamnardewad.com/atlas/
   COMPOSE_PROJECT_NAME=atlas-live
   ATLAS_DB_PORT=5434
   ATLAS_DATABASE_URL=postgresql://atlas:atlas@localhost:5434/atlas
   ```

3. Start the live database and index the repos you want to show. To copy an index you
   already have in a dev database instead, restore it before the first migrate:

   ```bash
   cd ~/atlas-live/app
   set -a && . ~/atlas-live/live.env && set +a
   make up
   docker compose -p atlas exec -T db pg_dump -U atlas -Fc atlas \
     | docker compose -p atlas-live exec -T db pg_restore -U atlas -d atlas --no-owner
   ```

4. Start it with `~/atlas-live/start.sh` and stop it with `~/atlas-live/stop.sh`. Start
   brings up Docker, the database, the server and the tunnel. It keeps the Mac awake while
   the server runs. It runs the tunnel itself. Skip `cloudflared service install`.

5. To start it at every login:

   ```bash
   sed "s|__HOME__|$HOME|g" deploy/mac/local.atlas.live.plist \
     > ~/Library/LaunchAgents/local.atlas.live.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.atlas.live.plist
   ```

   It also runs once right away. Its output goes to `~/atlas-live/login.log`.

6. To put new commits live, push them and run `~/atlas-live/update.sh`. It pulls, updates
   the dependencies, rebuilds the UI and restarts. The site is down for about half a
   minute.

7. To back up the live database each night at 03:30:

   ```bash
   sed "s|__HOME__|$HOME|g" deploy/mac/local.atlas.backup.plist \
     > ~/Library/LaunchAgents/local.atlas.backup.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.atlas.backup.plist
   ```

   The copies go to `~/atlas-live/backups`, one a day, and the newest seven stay. A Mac
   that was asleep at 03:30 makes the copy when it wakes. Each run adds a line to
   `~/atlas-live/backup.log`. To make one now, run `~/atlas-live/backup.sh`.

   To restore one, stop the site, empty the database and load the copy:

   ```bash
   ~/atlas-live/stop.sh
   cd ~/atlas-live/app && set -a && . ~/atlas-live/live.env && set +a && make up
   docker compose -p atlas-live exec -T db psql -U atlas -d atlas \
     -c "drop schema public cascade; create schema public;"
   docker compose -p atlas-live exec -T db pg_restore -U atlas -d atlas --no-owner \
     < ~/atlas-live/backups/atlas-2026-12-13.dump
   make down && ~/atlas-live/start.sh
   ```

While the live copy runs, `make serve` in your working copy clashes on port 8000. Use
`uv run atlas serve --port 8001` there.

## Checking things

- **Health.** `/atlas/health` through the Worker works without the secret. Called on the
  tunnel's hostname directly it needs the `X-Atlas-Proxy` header like every other route.
- **Spend.** In demo mode Atlas records each day's spend in the `spend` table:
  `docker compose exec db psql -U atlas -c "select * from spend order by day desc"`.
  On a Mac set up as above, add `-p atlas-live` after `docker compose`.
- **Worker tests.** `npm test` in `deploy/cloudflare/` runs them without a Cloudflare
  account.

## Gotchas

- **Build and server must agree.** The UI built with `BASE=/atlas/` only works under
  `/atlas`. Locally, rebuild with plain `make web` to use it at `/`.
- **A page of your own under `/atlas` is hidden.** Both routes go to the Worker.
- **Keep the secret out of git.** It lives in the server's `.env` and as a Wrangler secret.
  If it leaks, make a new one and update both places.
