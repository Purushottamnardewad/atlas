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
Worker or the demo limits.

## What you need

- The domain on Cloudflare (it already is)
- A server that stays on, with Docker, Python 3.12, uv, Node 22 and git. 2 GB of RAM is
  enough for the embedding model
- The Anthropic key from a separate workspace with a monthly spend limit

## 1. Set up Atlas on the server

Follow the install steps in the main [README](../README.md), then index the repos you want
to show. Build the UI for the `/atlas` path:

```bash
make web BASE=/atlas/
```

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

## 4. Link it from your portfolio

Point the project card at `https://purushottamnardewad.com/atlas/`.

## Checking things

- **Health.** `/atlas/health` also needs the secret. Send the header from your monitor.
- **Spend.** In demo mode Atlas records each day's spend in the `spend` table:
  `docker compose exec db psql -U atlas -c "select * from spend order by day desc"`.
- **Worker tests.** `npm test` in `deploy/cloudflare/` runs them without a Cloudflare
  account.

## Gotchas

- **Build and server must agree.** The UI built with `BASE=/atlas/` only works under
  `/atlas`. Locally, rebuild with plain `make web` to use it at `/`.
- **A page of your own under `/atlas` is hidden.** Both routes go to the Worker.
- **Keep the secret out of git.** It lives in the server's `.env` and as a Wrangler secret.
  If it leaks, make a new one and update both places.
- **Not covered yet:** Turnstile against scripted adds. Example questions for repos
  other than Django are still to do.
