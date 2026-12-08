
# Fire Arena

Fire Arena is a Flask storefront and Telegram bot for Free Fire profile likes, diamonds and memberships. The public catalog is available at /app. The Telegram bot and Mini App use a shared UTC quota for free requests. Paid packages use a separate order flow. Community XP and earlier activity remain available at /app/community.

## Production activation

1. In Telegram, use [@BotFather](https://t.me/BotFather) to revoke and replace the token for the existing bot. Enter the replacement as BOT_TOKEN in the [Render service environment](https://dashboard.render.com/web/srv-dcboamsipgvc73fnisj0/env) and set TELEGRAM_TOKEN_ROTATED=1 in the same save. The flag enables the bot webhook, Bot API operations and the fallback for Telegram clients that sign in with HMAC. The Mini App can sign in independently using Telegram’s production Ed25519 signature.
2. Keep the existing PostgreSQL DATABASE_URL, APP_URL, SECRET_KEY, WEBHOOK_SECRET and DASHBOARD_PASSWORD configured in Render. ADMIN_IDS is a comma-separated list of the Telegram user IDs allowed into the Mini App admin screen. Append new IDs to this setting and deploy to apply changes. Use BOT_MODE=webhook in production. The default when APP_URL is set is webhook.
3. Verify /health and the Render startup logs. Health should report postgresql, telegram_auth enabled and telegram_bot enabled. Look for "Telegram webhook registered". Open the Mini App from the bot chat and verify it recognizes your Telegram account. Run /profile and, as an administrator in the bot's private chat, /remain.
4. In the Mini App's Admin settings, configure the daily quota and any public @channel usernames. The bot must be an administrator in each required channel for Telegram to return authoritative membership results. An empty list removes the requirement.

Startup creates the additional tables in a PostgreSQL transaction and seeds the three disabled Likes packages once. Startup keeps the existing user, usage, referral, request, wallet, reward-claim, broadcast and settings tables. The old community coins and XP remain separate from the redeemable point ledger.

## Free likes provider

The [reference bot](https://github.com/itz-paglu/Free-Fire-Like-Bot/blob/db13a50163a3b9b455f1e4a23e609a433a0c0a7e/main.py) has a placeholder URL in its visible GET call and a packed Python block. Its public sources provide no verifiable supplier contract, prices, subscriptions, credentials or supported-region list. Fire Arena has a disabled-by-default adapter for a supplier with the matching public JSON contract. The configured receiver must explicitly authorize this use.

Use LIKES_API_PROVIDER for the trading name, LIKES_API_URL for the supplier's HTTPS endpoint, LIKES_API_REGIONS for its approved subset of BD, IND, BR, ID, US, SG, TH, ME, PK and EU, and LIKES_API_TOKEN for its credential. The adapter supports an explicitly configured header and prefix in LIKES_API_AUTH_HEADER and LIKES_API_AUTH_PREFIX. It sends uid and server_name, and reads status, UID, Region, PlayerNickname, LikesbeforeCommand, LikesafterCommand and LikesGivenByAPI where supplied. Confirm the supplier contract and verify it in an isolated environment before configuring Render. If the supplier uses a different response, authentication or method, implement its documented adapter before activation.

The shared reservation prevents simultaneous requests from exceeding the daily quota. Explicit provider rejections return the slot and remain in history. Timeouts and ambiguous responses remain unverified because the supplier may have received the request. They are never automatically resubmitted.

## Sales and fulfillment

The catalog begins with 100, 500 and 1,000 Likes at ৳20, ৳50 and ৳90. Diamonds and membership prices, regions and SKUs come from the approved supplier. In Admin → Catalog, set each package's supplier SKU, region, cost, display price, Stars charge and availability. Set AUTHORIZED_MANUAL_SUPPLIER only after establishing an authorized supplier relationship. Set SUPPORT_TELEGRAM_USERNAME to your store support contact before accepting purchases.

Telegram requires Stars for digital sales inside bots and Mini Apps. Fire Arena uses XTR invoices, checks order ID, buyer, price and currency at pre-checkout, and records verified successful payment updates before advancing fulfillment. BDT remains a catalog reference. For a separate website, [bKash's developer portal](https://developer.bka.sh/) documents merchant checkout and [SSLCommerz](https://sandbox-gw.sslcommerz.com/docs) documents hosted checkout and order validation. [Nagad](https://nagad.com.bd/) requires direct merchant onboarding and an integration contract. None of those gateways is used from the Telegram app. [Telegram's digital-goods payment rules](https://core.telegram.org/bots/payments-stars)

Use Admin → Orders to start processing a paid or points order with the authorized partner. Mark delivery or failure with the partner's unique receipt reference and private proof. Provide confirmed activation and expiry for memberships. Retry only when the supplier has confirmed failure. Refunds for undelivered Stars orders call Telegram's refund API. A refund remains pending if confirmation is unavailable. This release supports supplier-confirmed manual fulfillment. Automatic supplier delivery and player lookups require an approved supplier contract and an implementation for its API.

## Rewards

The default conversion is 3 points per diamond. A referral earns 15 points after the referred Telegram account receives its first verified paid delivery. Administrators can switch to manual referral approval. Only first-time account registration can attribute an invite. Admin settings control redemption availability, rate, caps and point refunds. Redemption reserves points atomically for an available diamond SKU and records its order. Community XP and old virtual coins have no redemption value.

Tasks can use Telegram membership checks or screenshot review. Link visits alone earn no points. Proof uploads are private. Public product and banner media are validated JPEG, PNG or WebP and re-encoded as WebP. The current app stores these small files in PostgreSQL to survive Render restarts.

Monetag supports [server postbacks for rewarded ads](https://docs.monetag.com/docs/postbacks/configuration/). Configure an approved Rewarded Interstitial zone only after Monetag has approved the app and the use of the rewards for Free Fire diamonds. Set MONETAG_ZONE_ID, MONETAG_SDK_URL (the HTTPS script URL supplied with the zone), MONETAG_POSTBACK_SECRET (32 or more URL-safe random characters) and MONETAG_APPROVED_FOR_DIAMOND_REWARDS=1. Keep the following callback URL and its secret private, including in access logs.

    https://YOUR-HOST/callbacks/monetag?secret=YOUR_SECRET&ymid={ymid}&zone_id={zone_id}&event_type={event_type}&reward_event_type={reward_event_type}&telegram_id={telegram_id}&request_var={request_var}

Credit is awarded only for an authenticated valued impression matching its single-use ad session, Telegram user and zone. The default cap is 3 per UTC day. If Monetag cannot supply the user identifier or approve the redemption flow, use verified promotional tasks while ads remain disabled.

## Development and tests

Use Python 3.12 and install requirements.txt. Provide local environment variables from .env.example. The app reads process environment variables. For direct development browsing, run the module with BOT_MODE=disabled. Use a separate BotFather test bot with no webhook and leave APP_URL unset for BOT_MODE=polling. Polling refuses to start when that bot already has a webhook.

    python -m pip install -r requirements.txt pytest
    python -m compileall -q .
    python -m pytest -q

To repeat tests on PostgreSQL, set TEST_DATABASE_URL to a disposable database. Tests reset all tables there. GitHub Actions runs JavaScript syntax checks and the test suite on both SQLite and PostgreSQL. Live supplier delivery, paid checkout, and ad rewards require credentials and verified provider test cases separately.
