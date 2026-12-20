# Astra Signals — commercial upgrade
This overlay ZIP contains only newly written web UI, independent signal analysis API, synthetic demo, and deployment/tests. It intentionally excludes upstream Beyond Tahir code, downloads and assets. Unzip into the root of **your own** astra-lie-detector checkout, replacing the existing `web/index.html` and `web/vercel.json` and adding the other files. Retain the upstream LICENSE and original files. The upstream license restricts redistribution/resale; obtain the author's permission before packaging or selling its original/modified software. This independent web engine does not call the upstream skill or use its assets.

## 1. Railway (new separate service)
Import the same GitHub repository; service Settings:
- Root directory: `/commercial-api`
- Dockerfile: `Dockerfile` inside that directory (if necessary set `RAILWAY_DOCKERFILE_PATH=Dockerfile`)
- Railway config file (if configured): `/commercial-api/railway.json`
- Build command: blank; start command: blank (Dockerfile runs Uvicorn).
- Health check: `/health` (service can be healthy in demo-only mode).
- **Attach a persistent Railway volume mounted at /data**. Single replica/worker only; SQLite is not a multi-replica queue. Set `DATA_DIR=/data`. Allocate sufficient CPU/RAM and disk, limit ingress/rate, monitor resource use. Do not put uploads or report storage in Vercel.
- Generate HTTPS Railway public domain. No need for Supabase or an OpenAI API key.

Set Railway Variables:
| Key | Value |
| --- | --- |
| STRIPE_SECRET_KEY | sk_test_... initially |
| STRIPE_PRICE_ID | price_... (active one-time USD price, suggested $2.99) |
| STRIPE_WEBHOOK_SECRET | whsec_... |
| FRONTEND_URL | https://your-frontend.vercel.app (exact origin, no path) |
| DATA_DIR | /data |
| ENABLE_LIVE_PAYMENTS | false until production review |

Create a Stripe one-time product/price in the same test account as the secret key. In the Stripe dashboard create a webhook/event destination at `https://YOUR-RAILWAY-DOMAIN/stripe/webhook`, subscribing to checkout.session.completed and checkout.session.async_payment_succeeded; copy its signing secret. No publishable key required because the Stripe-hosted Checkout URL is generated server-side. Checkout requires the webhook secret to be configured. The single price is read server-side and returned for display. The website displays a suggested $2.99 only in demo mode.

## 2. Vercel
- Open `web/config.js`; change `window.ASTRA_API_URL = "";` to your HTTPS Railway service origin (no trailing path).
- Vercel framework: Other; root directory: web; Build command: override empty; Install command: override empty; Output: . ; don't include outside-root files.
- Commit and redeploy. Existing Python skill files stay outside the frontend root. The original repository ignores *.mp4: force-add the new **synthetic** web sample, e.g. `git add -f web/assets/demo.mp4`. The UI is static, no npm install.
- Keep secret keys and price provisioning on Railway, never in config.js or frontend environment variables. Set FRONTEND_URL to the actual Vercel or custom domain and redeploy Railway when it changes.

## 3. Paid workflow
1. Select recording locally, consent to processing; 25 MB and 60 seconds maximum. Accepted extensions MP4/MOV/M4V/WebM/MKV/AVI; browser playback support varies. Video is sent directly to Railway, not Vercel.
2. Server validates actual media and performs original frame-motion/audio/pitch/quiet measurement. Raw media is only held in a temporary file during processing; the report is saved in SQLite and gated by an opaque access token. No payment is offered for invalid or failed analysis.
3. Server creates Stripe Checkout in payment mode, quantity one. Price ID and amount come from server configuration, never the browser. Checkout link expires; no automatic renewal. Purchaser must preserve browser access key.
4. Server verifies authoritative paid status, session binding, amount and currency via signed webhook and/or server-side Stripe retrieval, then unlocks the matching report. Unpaid or wrong-amount sessions cannot retrieve it. Duplicate checkout clicks use stable idempotency. Reports can be restored in the same browser, and downloaded as JSON or CSV. Attach the original clip locally again after redirect to replay timestamps; this attachment is not cryptographically matched to the server report.
5. Report access expires 24h from creation; periodic cleanup removes expired database rows (not a forensic deletion guarantee). Original video is not retained as a report asset. Backups may have separate retention. Stripe stores its own transaction data. No account or email recovery, automatic refunds, cross-device sync, or service-provider support dashboard yet. Explain retention and access recovery to buyers, configure a support contact/receipt, and disclose terms/refund policy before public release.

## 4. Operational limits and readiness
The new engine measures whole-picture changes and sound, not facial expressions, identity, speech content, intent, or deception. It uses independently written FFmpeg/NumPy logic. Estimated pitch describes periodic sound and can be influenced by music, noise, and codec artifacts. The original skill remains separate. Avoid employment, legal, diagnostic or other high-stakes judgments.

Payment is disabled by default, with an explicit live-charge switch. In test mode use Stripe test cards and verify real webhook and return behavior on actual deployed URLs. The integration includes bounded concurrency, size/length checks, anonymous hourly quota (peer address may be shared behind a proxy), a cap on pending reports and no charge until successful analysis; these are starter controls, not a substitute for commercial abuse protection, authenticated accounts, monitoring, privacy/terms review, load testing, refunds and recovery workflows. Set ENABLE_LIVE_PAYMENTS=true only after these operational checks. Configure real support and receipt delivery. Stripe API and webhook tests in this source are mocked, not actual payment transactions.

## 5. Tests
Install API requirements + httpx for tests. FFmpeg and ffprobe must be available:
```sh
python tests/test_commercial.py
node --check web/app.js
```
The browser test uses Playwright, a local Python static server, and mocked API responses:
```sh
cd web && python -m http.server 8769
# in another terminal, from repository root:
python tests/browser_test.py
```
Set CHROMIUM_PATH to an installed Chromium executable when needed.
