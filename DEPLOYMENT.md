# Deploying Cell Vault

Cell Vault is a Flask app backed by PostgreSQL. Tables are created automatically on first start.
The repository is set up for both **Render** (recommended) and **Vercel**.

## What you need (checklist)

**Accounts**
- [ ] GitHub, with this repository pushed
- [ ] Render, and/or Vercel
- [ ] Vercel only: a PostgreSQL database from Neon or Supabase (Render creates its own)
- [ ] An email account for sending mail. Gmail needs 2-Step Verification turned on.

**Secrets to create (never commit them)**
- [ ] `SECRET_KEY`: generate one with `python -c "import secrets; print(secrets.token_hex(32))"`
- [ ] `SECURITY_PASSWORD_SALT`: run the same command again for a second value
- [ ] `MAIL_PASSWORD`: a Gmail **App Password**. Create it under Google Account → Security → 2-Step Verification → App passwords.
- [ ] `DATABASE_URL`: Render fills this in. On Vercel, copy it from Neon/Supabase.

Render's blueprint generates `SECRET_KEY` and the salt for you.

**If old credentials were ever pushed to GitHub, replace them**
- [ ] Database password: change it in PostgreSQL, then update `DATABASE_URL` in your local `.env`
- [ ] Gmail App Password: revoke the old one, create a new one, and put it in `.env` and on the host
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
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USE_TLS`, `MAIL_USE_SSL` | for email | Gmail: `smtp.gmail.com`, `587`, `true`, `false` |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | for email | For Gmail use an App Password |
| `MAIL_DEFAULT_SENDER`, `MAIL_SENDER_NAME`, `MAIL_REPLY_TO` | no | Defaults to `MAIL_USERNAME` / "Cell Vault" |
| `UPLOAD_FOLDER` | no | Where photos and documents are written (see "Uploaded files") |
| `APP_BASE_URL` | no | Public URL, used for links in emails sent outside a request |

See `.env.example` for a complete local example.

## Render

1. Push this repository to GitHub.
2. In Render: **New → Blueprint**, choose the repository. `render.yaml` creates:
   - a web service running `gunicorn app:app` with a `/health` check, and
   - a free PostgreSQL database, connected through `DATABASE_URL`.
3. When prompted, enter `MAIL_USERNAME` and `MAIL_PASSWORD`. `SECRET_KEY` and the salt are generated for you.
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
   `FLASK_ENV=production` and the `MAIL_*` values.
3. Deploy.

## Uploaded files (profile photos, documents)

Both hosts give the app a temporary disk:

- **Vercel:** files go to `/tmp/uploads` and disappear when the function instance is recycled.
- **Render (free plan):** files are lost on every deploy or restart.
  On a paid plan, uncomment the `disk:` block and `UPLOAD_FOLDER` in `render.yaml` to keep them on a persistent disk.

Records in the database are never affected, only the uploaded files themselves.

## Checking email

After deploying, open the service's shell (Render: **Shell** tab) and run:

```
flask --app app send-test-email you@example.com
```
