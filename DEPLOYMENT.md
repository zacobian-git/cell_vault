# Deploying Cell Vault

Cell Vault is a Flask app backed by PostgreSQL. Tables are created automatically on first start.
The repository is set up for both **Render** (recommended) and **Vercel**.

## What you need (checklist)

**Accounts**
- [ ] GitHub, with this repository pushed
- [ ] Render, and/or Vercel
- [ ] Vercel only: a PostgreSQL database from Neon or Supabase (Render creates its own)
- [ ] Resend, for sending email, with your domain verified under **Domains**

**Secrets to create (never commit them)**
- [ ] `SECRET_KEY`: generate one with `python -c "import secrets; print(secrets.token_hex(32))"`
- [ ] `SECURITY_PASSWORD_SALT`: run the same command again for a second value
- [ ] `RESEND_API_KEY`: create one in Resend under **API Keys**
- [ ] `DATABASE_URL`: Render fills this in. On Vercel, copy it from Neon/Supabase.

Render's blueprint generates `SECRET_KEY` and the salt for you.

**If old credentials were ever pushed to GitHub, replace them**
- [ ] Database password: change it in PostgreSQL, then update `DATABASE_URL` in your local `.env`
- [ ] Resend API key (or Gmail App Password): revoke the old one, create a new one, and put it in `.env` and on the host
- [ ] `SECRET_KEY` / `SECURITY_PASSWORD_SALT`: use new values. Everyone is signed out once.

**After the first deploy**
- [ ] Open `https://<your-app>/health`. It should say `"status": "healthy"`.
- [ ] Register your account and check that the verification email arrives (look in spam too).
- [ ] Optional: run `flask --app app send-test-email you@example.com` from the Render **Shell** tab.

## Environment variables

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | yes | PostgreSQL connection string (`postgres://` is accepted too) |
| `SECRET_KEY` | yes | Long random string. The app refuses to start in production without it |
| `SECURITY_PASSWORD_SALT` | yes | Another random string |
| `FLASK_ENV` | no | `production` on servers |
| `RESEND_API_KEY` | for email | Sends through Resend's HTTPS API. When set, the SMTP settings are ignored |
| `MAIL_DEFAULT_SENDER` | for email | From address, on a domain verified in Resend (e.g. `noreply@yourdomain.com`) |
| `MAIL_SENDER_NAME`, `MAIL_REPLY_TO` | no | Display name (default "Cell Vault") and Reply-To |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USE_TLS`, `MAIL_USE_SSL` | SMTP only | Used only without `RESEND_API_KEY`. Render's free plan blocks SMTP ports |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | SMTP only | For Gmail use an App Password |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | for payments | Razorpay → Account & Settings → API Keys. Without them the pay buttons are off |
| `RAZORPAY_WEBHOOK_SECRET` | for payments | The secret of the webhook described under "Plans and payments" |
| `UPLOAD_FOLDER` | no | Where photos and documents are written (see "Uploaded files") |
| `APP_BASE_URL` | yes in production | Public URL, e.g. `https://cellvault.in`. Every link in emails and on printed QR labels is built from it, never from the request's Host header (which a sender can forge). On Render it defaults to `RENDER_EXTERNAL_URL` |
| `CRON_SECRET` | for reminders | Random string. Lets a cron call `/tasks/culture-reminders` to email culture observation reminders (see below) |
| `SUPPORT_EMAIL` | no | Inbox that gets an email for each new message from the Feedback page. Feedback is always kept in the super admin console (Feedback tab) |
| `SECURITY_ALERT_EMAIL` | recommended | Inbox for security alerts: locked accounts, one IP guessing many accounts, wrong 2FA codes, every super admin sign-in. Empty = `SUPPORT_EMAIL`. Alerts are also in the log and on the super admin Security page |
| `ALLOWED_ORIGINS` | no | Other sites allowed to call this app from the browser (CORS), comma-separated. Empty = only the app's own domain (`APP_BASE_URL`), which is all Cell Vault needs |
| `SUPERADMIN_ALLOWED_IPS` | no | The super admin console only from these IP addresses (comma-separated). Empty = from anywhere (2FA is still required) |
| `TRUSTED_HOSTS` | recommended | Your domain(s), comma-separated (e.g. `cellvault.in,www.cellvault.in`). Requests with any other `Host` header get a 400. Add any host your platform's health check uses. Empty = any host (links in emails are still built from `APP_BASE_URL`) |
| `DISABLE_HTTPS_REDIRECT` | no | `true` turns off the http → https redirect. Only for a server with no TLS in front of it |

See `.env.example` for a complete local example. Check a server's settings with `flask --app app check-env`:
in production the app refuses to start with a weak `SECRET_KEY`, without `DATABASE_URL`, or with debug mode on.

## Security notes

- **HTTPS.** In production every plain-http request is redirected to https and HSTS is sent. Behind your own
  nginx, the proxy must pass the scheme, or the redirect loops:
  `proxy_set_header X-Forwarded-Proto $scheme;` and `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`
  (Render and Vercel already do this). Serve only `static/` from nginx (`location /static/ { alias /var/www/cell_vault/static/; }`),
  never the project folder itself, or `.env` and the code become downloadable.
- **Super admins** must turn on two-factor authentication before the console opens, and are never remembered after
  the browser closes.
- **Sign-in protection.** 10 failed sign-ins for an address within 15 minutes lock it for the rest of that window
  (a password reset by email code lifts the lock); 30 failures from one IP block that IP. This is counted in the
  database, so it holds across every worker. Users get an email for a sign-in from a new device, a locked
  account and every password change.
- **Cookies** are `Secure`, `HttpOnly` and `SameSite=Lax`, named with the `__Host-` prefix in production.
  Remember-me lasts 30 days. (The first deploy with this change signs everyone out once.)

## Render

1. Push this repository to GitHub.
2. In Render: **New → Blueprint**, choose the repository. `render.yaml` creates:
   - a web service running `gunicorn app:app` with a `/health` check, and
   - a free PostgreSQL database, connected through `DATABASE_URL`.
3. When prompted, enter `RESEND_API_KEY` and `MAIL_DEFAULT_SENDER` (leave `MAIL_USERNAME` / `MAIL_PASSWORD` empty). `SECRET_KEY` and the salt are generated for you.
4. Open the service URL and register the first account.

Without the blueprint, use **New → Web Service** with:
- build `pip install -r requirements.txt`
- start `gunicorn app:app --preload --workers 2 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT`
- the variables above.

## Vercel

Vercel has no built-in PostgreSQL. Create one first, for example on Neon (Vercel Marketplace → Neon) or Supabase,
and copy its connection string.

1. **Add New → Project**, import the repository. No framework preset is needed: `vercel.json` routes every request to
   `api/index.py`, which loads the Flask app.
2. Under **Settings → Environment Variables**, add `DATABASE_URL`, `SECRET_KEY`, `SECURITY_PASSWORD_SALT`,
   `FLASK_ENV=production`, `RESEND_API_KEY` and `MAIL_DEFAULT_SENDER`.
3. Deploy.

## Culture observation reminders (email)

When someone plans the next observation of a culture, Cell Vault emails a reminder on that date
(the culture's owner and the person who planned it). The app has no timer of its own, so a cron has to call
`/tasks/culture-reminders` with the header `Authorization: Bearer <CRON_SECRET>`. Each run sends everything due
within the next 18 hours (or overdue by up to 2 days), once per planned observation.

- **Vercel:** set `CRON_SECRET`. The cron in `vercel.json` runs daily at 01:30 UTC (07:00 IST) and Vercel sends the header itself.
- **Render (free):** set `CRON_SECRET` and add a daily job on an external scheduler such as cron-job.org:
  `GET https://<your-app>/tasks/culture-reminders` with the header above. Or, from a shell:
  `flask --app app send-culture-reminders`.

Without `CRON_SECRET` the endpoint answers 404 and no reminders are sent.

## Phone app (PWA) and push notifications

Cell Vault can be installed on phones and computers from the **Phone app** page in the menu (`/app`). Nothing has
to be set up for installing; it needs HTTPS, which the VPS already has.

Push notifications send the culture reminders above to phones as well as by email:

1. `cd /var/www/cell_vault && venv/bin/pip install -r requirements.txt` (adds `pywebpush`)
2. `venv/bin/flask --app app generate-vapid-keys`, then copy the three lines it prints into `.env`.
   Set `VAPID_SUBJECT` to a `mailto:` address you read. Never change the keys afterwards: every phone would have
   to turn notifications on again.
3. `systemctl restart cellvault`
4. On a phone: open the site, menu > **Phone app** > install > open the app > **Turn on notifications** > **Send a test**.

Reminders are sent by the same daily cron as the emails, so the cron above must be set up.
On iPhone, notifications only work in the installed app (iOS 16.4 or later), not in Safari itself.

## Uploaded files (profile photos, documents)

Both hosts give the app a temporary disk:

- **Vercel:** files go to `/tmp/uploads` and disappear when the function instance is recycled.
- **Render (free plan):** files are lost on every deploy or restart.
  On a paid plan, uncomment the `disk:` block and `UPLOAD_FOLDER` in `render.yaml` to keep them on a persistent disk.

Records in the database are never affected, only the uploaded files themselves.

## Plans and payments (Razorpay)

There are three plans. Prices and limits are in `core/plans.py`.

| | Bench (free) | Lab | Core facility |
|---|---|---|---|
| Cell lines | 2 | unlimited | unlimited |
| Freezer map, storage, usage logs, CSV import/export, analytics | ✓ | ✓ | ✓ |
| Team workspace (add/invite members, roles) | | ✓ | ✓ |
| Cultures, growth curves, document vault, activity log | | ✓ | ✓ |
| Freezer temperature & LN2 logs with email alerts | | ✓ | ✓ |
| Per-member permissions, custom roles | | | ✓ |

- A plan is bought for 1 month or 1 year at a time, in INR or USD (USD needs international payments
  switched on in your Razorpay account). Paying again extends it; upgrading starts the new plan at once.
- Members of a workspace get the workspace owner's plan.
- When a plan runs out, nothing is deleted: the extra features lock again until it is renewed.
- **Free trial:** every account can try Lab once for 30 days from **Plan & billing**, without a card.
  Accounts that already paid, or had a plan set by hand, are not offered it.
- **GST:** rupee prices get 18% GST added at checkout. Dollar prices carry none.
- **Auto-renewal:** at checkout the customer ticks *Renew automatically* (on by default). This uses
  Razorpay Subscriptions, which you need to enable in the Razorpay dashboard. Each charge extends the plan,
  and the customer can turn it off on the billing page. Unticked, they pay once.
- **Invoices:** every payment gets a numbered PDF invoice (`CV/2026-27/0001`, …), linked on the billing
  page and in the receipt email. Set `GST_SELLER_NAME`, `GST_SELLER_GSTIN`, `GST_SELLER_ADDRESS` and
  `GST_SELLER_STATE` so they are proper tax invoices (CGST + SGST within your state, IGST for other states).
  Customers add their own GSTIN and state under *Invoice details*.

**Set up**
1. Add `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` (start with the *test* keys).
2. In Razorpay → **Webhooks** → **Add new webhook**: URL `https://<your-app>/billing/webhook`, choose a secret,
   tick `payment.captured`, `order.paid`, `payment.failed`, `subscription.activated`, `subscription.charged`,
   `subscription.halted`, `subscription.cancelled` and `subscription.completed`. Put the secret in `RAZORPAY_WEBHOOK_SECRET`.
   The webhook unlocks the plan even if the customer closes the tab right after paying.
3. Pay once on **Plan & billing** with a [test card](https://razorpay.com/docs/payments/payments/test-card-details/),
   check the plan unlocks, then switch to the live keys.

**Giving a plan by hand** (existing customers, offline payments, demos), from the Render **Shell**:

```
flask --app app set-plan someone@lab.org lab --days 365
flask --app app set-plan someone@lab.org core --days 0      # 0 = no end date
flask --app app set-plan someone@lab.org bench              # back to free
```

## Checking email

After deploying, open the service's shell (Render: **Shell** tab) and run:

```
flask --app app send-test-email you@example.com
```
