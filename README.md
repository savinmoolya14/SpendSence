# SpendSense

**Your money, in perspective.** SpendSense is a local-first expense analyzer for importing bank CSVs, categorizing purchases, tracking budgets, and spotting spending patterns.

## Run the app

Requirements: Node.js 20+ and Python 3.11+.

```powershell
npm install
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn backend.app:app --reload
```

Keep the API running. In a second terminal, run `npm run dev` and open `http://localhost:5173`. Vite proxies sign-in requests to the local API. The API loads local settings from `.env` and defaults to SQLite at `./spendsense.db`; set `DATABASE_URL` to use PostgreSQL. Swagger docs are at `http://localhost:8000/docs`.

When SMTP is not configured, forgot-password works in local development through a one-time link displayed only for direct loopback requests. Remote access requires SMTP delivery; password reset links expire after 30 minutes and can only be used once.

## Features

- CSV import with bank-header aliases, editable review, duplicate detection, income/expense detection, category suggestions, and CSV export. Transactions can also be added, edited, searched, filtered, sorted, selected in bulk, and deleted.
- Monthly category budgets, cash-flow dashboard, yearly and monthly insights, month-end forecast, recurring-payment estimates, and unusual-transaction alerts.
- Multiple isolated local workspaces, custom merchant categorization rules, a local question assistant, dark mode, and JSON backup/restore for browser-local finance data.
- Account registration and sign-in, optional email verification and authenticator MFA, password recovery and changes, and session review/revocation. Transaction and budget data remains in the browser.
- FastAPI service for account security and transaction analysis. Its optional classifier uses a scikit-learn TF-IDF/logistic-regression model when enough labeled examples are supplied, with transparent keyword rules as a fallback.
- PostgreSQL-ready account persistence behind `DATABASE_URL`; SQLite keeps the demo easy to run locally.

## CSV format

The importer recognizes date, merchant/description/payee/narration, amount, credit/deposit, debit/withdrawal, and transaction-type columns. Category, location, and payment method are optional. Explicit type labels and separate credit/debit columns determine the direction; mixed signed amount columns treat positive values as income and negative values as expenses. A plain unsigned amount column defaults to expenses. Amounts are stored as positive values with a separate direction. Export writes `date,merchant,category,location,amount,direction,method`.

## Privacy notes

Account profiles, salted password hashes, and hashed sessions are stored in PostgreSQL. Expense data remains local in the browser and is stored under an account-specific key. The old shared local dataset is assigned once to the first account signed in on that browser.


## Production deployment

SpendSense can be deployed as a static, local-first web app. The deployment runs a frontend, FastAPI account service, and PostgreSQL. Account profiles, password hashes, and hashed session tokens are stored in PostgreSQL; finance content remains in each signed-in user's browser profile.

Requirements: Docker Engine with the Compose plugin.

Copy `.env.example` to `.env`. Set `POSTGRES_ADMIN_PASSWORD` and `SPENDSENSE_DB_PASSWORD` to different random 64-character hexadecimal values. For a remote HTTPS site, set `PUBLIC_ORIGIN` to the exact browser origin (for example, `https://spendsense.example.com`) and set `COOKIE_SECURE=true`. Configure `SMTP_HOST`, `SMTP_PORT`, and `SMTP_FROM` for password recovery; add `SMTP_USERNAME` and `SMTP_PASSWORD` when the relay requires authentication. Set `EMAIL_VERIFICATION_REQUIRED=true` only when SMTP delivery is ready. Set a stable `MFA_ENCRYPTION_KEY` if you want authenticator MFA enabled. Keep `.env` private; it is excluded from Git and Docker build contexts.

Before starting the services, run the production preflight and validate the Compose file. The preflight reports missing settings without printing their values:

```sh
python deploy/preflight.py --production
docker compose config --quiet
docker compose up --build -d
```

The web container binds only to `127.0.0.1:8080` by default so a same-host TLS reverse proxy can sit in front. Do not expose the HTTP port publicly. The reverse proxy must redirect HTTP to HTTPS, forward the original client IP in `X-Forwarded-For`, and emit HSTS. Its HTTPS origin must exactly match `PUBLIC_ORIGIN`; set `SPENDSENSE_PORT` to change the loopback bind port. Open `http://localhost:8080` only for local HTTP use, with `COOKIE_SECURE=false`.

After startup, check `docker compose ps` and confirm the web, API, and database services report healthy. Use `docker compose logs spendsense-api` to inspect startup or SMTP delivery failures; logs never include reset tokens or SMTP credentials.

The login service requires the API and PostgreSQL services from Compose; static-only hosting does not provide account login. Configure a same-host TLS reverse proxy that forwards the original client IP in X-Forwarded-For, redirects HTTP to HTTPS, and emits HSTS. Its HTTPS origin must match PUBLIC_ORIGIN and COOKIE_SECURE must be true.

A changed scheme, hostname, or port creates a different browser storage origin. Users should export a SpendSense JSON backup before moving the app to a new origin and restore it after opening the new deployment.

Passwords use salted PBKDF2-HMAC-SHA256 hashes. Sessions use HttpOnly, SameSite=Strict cookies with hashed tokens in PostgreSQL. Auth requests require the configured Origin, and Nginx limits auth traffic per client IP. The API and database have no published ports and use isolated networks. PostgreSQL has a separate superuser password and a restricted application role. Finance records remain browser-local and partitioned by account. Password recovery is available when SMTP is configured; reset links expire after 30 minutes and can only be used once. Set `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, and (when required) `SMTP_USERNAME` / `SMTP_PASSWORD` in `.env`, then recreate the API service. Password changes revoke every active login session. Set `EMAIL_VERIFICATION_REQUIRED=true` to require a 24-hour email verification link for newly registered accounts; existing accounts remain signed in as before. Verification email uses the SMTP settings above. Optional authenticator MFA is available from the account menu. It uses TOTP apps, encrypted server-side secrets, and one-time recovery codes. Generate `MFA_ENCRYPTION_KEY` as shown in `.env.example` before setup and keep it backed up; losing or changing it makes existing MFA secrets unreadable. Alembic applies database migrations when the API starts. The initial baseline creates any missing application tables and adopts existing tables without dropping or rewriting their data; future schema changes should be added as Alembic revisions. Back up PostgreSQL before upgrades and test restores regularly. Encrypt the host disk or database volume at rest. Keep browser JSON backups separate; those contain the actual finance data.

Back up account records from PowerShell with:

```powershell
New-Item -ItemType Directory -Force backups
docker compose exec -T spendsense-db pg_dump -U spendsense_app -d spendsense > backups/spendsense-accounts.sql
```

The backup directory is ignored by Git. Store copies outside the host and test restoring to an empty database. Use the app's JSON backup/export for transactions, which are not stored in PostgreSQL.
