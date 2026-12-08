# Free Fire Telegram Demo Bot

A Telegram request bot with a Flask admin dashboard, PostgreSQL persistence, daily usage limits, channel-membership checks, and Render deployment configuration.

## Important: MOCK mode only

This project intentionally uses a local mock provider. It creates clearly labelled demo responses and **does not contact Free Fire, change game accounts, or deliver real likes**. Do not present simulated numbers as real game results. A real provider should only be integrated if you have explicit authorization and an API contract permitting the operation.

## Features

- Telegram Mini App with UID submission, profile, quota meter, and request history
- Secure Telegram `initData` HMAC verification on every Mini App API request
- `/start`, `/help`, `/like REGION UID`, `/remain`
- Optional required-channel membership verification
- One daily request per user by default (UTC day)
- Atomic daily quota reservation (PostgreSQL/SQLite)
- User ban/unban and per-user daily limits
- Admin commands: `/admin`, `/stats`, `/ban`, `/unban`, `/setlimit`
- Stage 4: admin-only broadcast with audience preview, explicit confirmation, queued delivery and sent/failed counts
- Stage 4: persistent maintenance mode that blocks demo requests for non-admin users
- Stage 4: referral deep links with one referral attribution per Telegram user; referral tracking does not grant rewards
- Stage 4: seven-day request and user-growth analytics
- Password-protected web dashboard with user management and recent demo requests
- Telegram webhook endpoint with secret-token validation
- PostgreSQL in production; SQLite fallback for local testing
- Render Blueprint configuration and health endpoint

## Stage 4 admin tools

Open the Mini App's **ADMIN** tab using the configured Telegram administrator account.

- **Broadcast:** write a message, preview the non-banned audience, then explicitly confirm sending. Recent job counts show sent and failed deliveries. A job interrupted by a service restart is marked `interrupted`; it is not silently replayed.
- **Maintenance:** switch maintenance mode on or off. Non-admin demo requests are blocked while administrators retain access.
- **Analytics:** review the previous seven UTC days of demo requests, new users and referral totals.
- **Referrals:** each player can copy a personal `/start ref_<id>` invite link. Self-referrals and repeat attributions are rejected. This demo tracks referrals only and does not issue rewards.

Broadcast delivery runs in the web service process. Keep a single Render web-service instance for this implementation; a future multi-instance deployment should move broadcast execution to a dedicated durable queue/worker.

## Telegram Mini App

- The `/start` command provides an **Open Free Fire Mini App** button when `APP_URL` is an HTTPS URL. The bot also configures Telegram's persistent menu button.
- Mini App URL: `https://YOUR-RENDER-SERVICE.onrender.com/app`
- The Mini App authenticates users using Telegram Web Apps `initData`; the backend verifies the signature and rejects direct browser/API access without a valid Telegram session.
- API endpoints: `GET /api/me`, `GET /api/history`, and `POST /api/like`.
- The interface is a mobile-first, Free Fire-inspired community demo UI. It is not an official Garena product.

## Deploy to Render

1. Create a Telegram bot with **@BotFather** and copy its token.
2. Push this project to GitHub. Do not commit `.env` or real credentials.
3. In Render, choose **New → Blueprint**, connect this repository, and apply `render.yaml`.
4. In the web service Environment settings, set:
   - `BOT_TOKEN`: your BotFather token
   - `APP_URL`: the exact public Render service URL, e.g. `https://your-service.onrender.com`
   - `ADMIN_IDS`: your numeric Telegram user ID(s), comma-separated
   - `DASHBOARD_PASSWORD`: a long unique password
5. Render generates `WEBHOOK_SECRET` and `SECRET_KEY`. The Blueprint also provisions PostgreSQL and sets `DATABASE_URL`.
6. Wait for deploy. Open `https://your-service.onrender.com/health`; it should return `{"status":"healthy","mode":"MOCK"}`.
7. Open `/dashboard/login` on your Render URL and sign in with `DASHBOARD_USERNAME` (default `admin`) and your dashboard password.
8. Send `/start` to your Telegram bot and open the Mini App button. Submit a demo UID to test the Mini App. Text commands `/like BD 123456789` and `/remain` remain available.

Render free services may sleep when idle, and free database availability, retention, and limits can change. Check current Render plan details before relying on free-tier persistence or uptime.

## Local run (PC or Termux)

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` with your own credentials. This starter uses webhook mode and expects a public `APP_URL`; for local development, expose the app through a secure tunnel. Do not run polling and webhook simultaneously for the same bot token.

```bash
set -a
. ./.env
set +a
python main.py
```

## Telegram setup notes

- Add the bot as an administrator in each required channel if membership checks are enabled; it needs permission to read membership.
- `REQUIRED_CHANNELS` accepts comma-separated public channel usernames such as `@my_channel`.
- `ADMIN_IDS` must contain numeric Telegram user IDs, not usernames.
- Use `/admin` in Telegram to view admin commands.
- `/setlimit USER_ID default` restores the global limit; `/setlimit USER_ID 0` disables requests for that user.

## Security checklist

- Never share or commit the bot token, dashboard password, database URL, or secret keys.
- Use HTTPS and a strong dashboard password.
- Restrict dashboard access at the hosting/network layer if stronger access control is required.
- Keep Render environment variables private and rotate the bot token if it leaks.
- The dashboard uses cookie sessions; set a strong `SECRET_KEY`.
- This starter does not include CSRF tokens or multi-factor authentication. Add them before exposing the dashboard to a high-risk production environment.
- The dashboard currently has one shared operator login. Keep it private.

## Project layout

```text
main.py
templates/
  login.html
  dashboard.html
  miniapp.html
static/
  style.css
  miniapp.css
  miniapp.js
requirements.txt
render.yaml
.env.example
README.md
```
