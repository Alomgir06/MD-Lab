# Deployment

## Current production

| Part | Where | Notes |
|---|---|---|
| Website | Vercel project `md-lab`, region `bom1` | https://www.mdlabbd.com (mdlabbd.com redirects here; the Vercel aliases mdlab-bd.vercel.app and md-lab-seven.vercel.app still work) |
| Database and file store | Supabase project `md-lab`, schema `mdlab` | pooler on port 6543 |
| GPU worker | Modal app `mdlab-worker` | NVIDIA T4, checks the queue every 10 minutes |

The Vercel project is **not** linked to this Git repository. Deployments are made by uploading
`deploy-vercel/` and then the code bundle.

## Secrets: where each one lives

None of these are in this repository. Keep a copy in a password manager.

| Variable | Set in | Purpose |
|---|---|---|
| `DATABASE_URL` | Vercel | Supabase Postgres connection |
| `MDLAB_SECRET` | Vercel | Signs session cookies |
| `MDLAB_WORKER_TOKEN` | Vercel **and** Modal secret `mdlab` | Lets GPU workers talk to the site. Comma-separated to rotate: put `old,new` on the site, move the workers to `new` one at a time, then drop `old`. Keep it a Vercel **Sensitive** variable so its value cannot be read back. |
| `MDLAB_ADMIN_EMAIL`, `MDLAB_ADMIN_PASSWORD` | Vercel | The admin account, created at start-up |
| `MDLAB_CODE_SHA256` | Vercel | sha256 of the approved site bundle |
| `MDLAB_ASSET_SHA256` | Vercel | sha256 of the approved media bundles |
| `MDLAB_PUBLIC_URL` | Vercel | Public address for payment return links |
| `MDLAB_PAID_PACKS` | Vercel | `0` keeps paid packs as "coming soon" |
| `MDLAB_BKASH_NUMBER`, `MDLAB_NAGAD_NUMBER`, `MDLAB_ROCKET_NUMBER` | Vercel | Manual mobile-banking payments |
| `MDLAB_RESEND_API_KEY` *or* `MDLAB_SMTP_*` | Vercel | Sends confirmation, password-reset and job-finished email. With neither set, the site says sending is off and keeps working. |
| `MDLAB_MAIL_FROM` | Vercel | The From address; the provider must have verified it |
| `SSLCOMMERZ_STORE_ID`, `SSLCOMMERZ_STORE_PASSWORD`, `SSLCOMMERZ_SANDBOX` | Vercel | Card/mobile gateway (when live) |
| `MDLAB_SERVER` | Modal secret `mdlab` | The site address the worker calls |

A full template is in [`.env.example`](../.env.example).

## Updating the website

```bash
# 1. edit server/ (app.py, templates/, static/)
python3 tools/make_code_bundle.py /tmp/mdlab-code-N.zip     # prints the sha256
# 2. Vercel → md-lab → Settings → Environment Variables: set MDLAB_CODE_SHA256 to that value
# 3. Redeploy (Deployments → … → Redeploy)
# 4. Open https://www.mdlabbd.com/setup/code and upload /tmp/mdlab-code-N.zip
```

The bundle is deterministic: the same `server/` always gives the same sha256.

## Deploying `deploy-vercel/` from scratch

```bash
cd deploy-vercel
vercel link            # choose the md-lab project
vercel deploy --prod
```

`vercel.json` pins the region to `bom1` (Mumbai, closest to Bangladesh) and `.python-version` to 3.12.

## Optional: deploy from GitHub automatically

Vercel can be linked to this repository (Project → Settings → Git). Because the site runs from an uploaded
bundle, a push would only redeploy the loader; step 4 above is still needed for site changes. Decide before
linking.

## Turning email on

Cloudflare Email Routing receives mail at `contact@mdlabbd.com` but cannot send, so sending needs a provider.
Set **one** of these on Vercel and redeploy; nothing else changes:

- `MDLAB_RESEND_API_KEY` — Resend, whose free tier covers a student server (100 messages a day, 3,000 a month).
- `MDLAB_SMTP_HOST`, `MDLAB_SMTP_PORT`, `MDLAB_SMTP_USER`, `MDLAB_SMTP_PASSWORD`, `MDLAB_SMTP_SSL` — any SMTP
  provider.

Then set `MDLAB_MAIL_FROM` to an address the provider has verified. `/admin` shows whether sending is on and
the last 15 messages with their result, so a wrong key shows up at once rather than silently losing mail. It
also has a **Send a test message to myself** button, which writes only to the signed-in admin's own address.
Until sending is on, `require_verified_email=auto` treats every account as confirmed, so nobody is locked out;
once it is on, new accounts have to confirm their address before their first run.

### Resend, step by step

1. Create a free account at `resend.com` and add the domain `mdlabbd.com` (region does not matter much;
   the closest is fine).
2. Resend then shows three DNS records. Add them in Cloudflare DNS, each **DNS only** (grey cloud):
   `MX send` → `feedback-smtp.<region>.amazonses.com` priority 10, `TXT send` → `v=spf1 include:amazonses.com ~all`,
   and `TXT resend._domainkey` → the long `p=…` key Resend generated.
   The SPF record sits on the `send` subdomain, so the apex SPF that Cloudflare Email Routing added stays
   untouched — do not replace it, and leave the three `mx.cloudflare.net` MX records alone or incoming mail
   to `contact@mdlabbd.com` stops.
3. Press Verify in Resend. It usually passes within minutes.
4. Create an API key in Resend (sending permission is enough), add it on Vercel as `MDLAB_RESEND_API_KEY`
   with type *Sensitive*, and redeploy.
5. Sign in to `/admin` and press **Send a test message to myself**.

`MDLAB_MAIL_FROM` can stay at `MD Lab <contact@mdlabbd.com>` once the apex domain is verified: Resend signs
with DKIM on the apex, and replies land in the Cloudflare Email Routing inbox.

## Running on your own server instead

Any Linux VPS works: run `server/` with `uvicorn` behind Caddy or Nginx, set `MDLAB_TRUST_PROXY=1` and
`MDLAB_SECURE_COOKIE=1`, and keep `MDLAB_DATA_DIR` backed up. SQLite is used when `DATABASE_URL` is unset.

## Video tutorial

The tutorial on the home page and the guides is HLS (a playlist plus ~6 s segments) stored in the
database as `media/tutorial/*` and served by `/media/tutorial/NAME`. To replace it, run
`python3 tools/make_tutorial_assets.py VIDEO.mp4 CAPTIONS.srt OUTDIR`, add the printed hashes to
`MDLAB_ASSET_SHA256` (comma-separated), redeploy, and upload each zip at `/setup/assets`. Each zip
stays under 4 MB because the host limits one upload to about 4.5 MB.

