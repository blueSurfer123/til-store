# TIL Store

Game Distribution Platform | ELEC3609 Group 5 (Fri-13-16-05)

> **Group project — published with team consent.**

> **Status:** covers the current state of `main` plus the authentication work in
> this branch. Sections marked _TODO_ are completed as those features land.

## Project Overview

TIL Store (PLAY_STORE) is a web platform where independent developers publish games
for sale and gamers buy and download them. Every account is either a **Gamer** or a
**Developer**.

**Main features (MVP):**
- Registration and sign-in with role-based access (Gamer / Developer)
- Published game catalogue with search and category filtering
- Purchase flow with order creation, payment, and duplicate-purchase blocking
- Personal library with ownership-checked downloads
- Developer game management (create / edit / publish / unpublish listings)
- Purchase history, refund requests, and profile management

- **Framework:** Django 5.2 (MVT) + Django REST Framework
- **Database:** PostgreSQL 16 (SQLite fallback for quick local runs / tests)
- **Language:** Python 3.12+

## Prerequisites

- Python 3.12 or newer
- PostgreSQL 16 (or use the SQLite fallback, see Configuration)
- Git

## Installation

All commands are run from the `til_project/` folder (the one containing `manage.py`).

```bash
# 1. Clone
git clone https://github.com/blueSurfer123/til-store.git
cd til-store/til_project

# 2. Virtual environment
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows:
.venv\Scripts\activate

# 3. Dependencies
pip install -r requirements.txt

# 4. Environment file (required: debug mode and the dev secret key come from it)
cp ../.env.example ../.env
```

Dependencies (pinned in `requirements.txt`):

| Package | Version | Purpose |
|---|---|---|
| Django | 5.2.17 | Web framework |
| djangorestframework | 3.18.0 | REST API |
| Pillow | 12.3.0 | Image handling (cover images, profile images) |
| psycopg[binary] | 3.2.3 | PostgreSQL driver |

### Database setup (PostgreSQL)

Full step-by-step instructions (macOS and Windows) are in [`INSTALL.txt`](INSTALL.txt).
Summary: create the database and user (local dev credentials, shared by the team):

```sql
CREATE DATABASE til_db;
CREATE USER til_user WITH PASSWORD 'til_dev_password';
ALTER ROLE til_user SET client_encoding TO 'utf8';
ALTER ROLE til_user SET default_transaction_isolation TO 'read committed';
ALTER ROLE til_user SET timezone TO 'UTC';
GRANT ALL PRIVILEGES ON DATABASE til_db TO til_user;
ALTER DATABASE til_db OWNER TO til_user;
```

### Build and run

```bash
python manage.py migrate
python manage.py seed_dev_data     # categories + demo accounts (see below)
python manage.py createsuperuser   # your own admin login
python manage.py runserver
```

Open http://127.0.0.1:8000/ for the app and http://127.0.0.1:8000/admin/ for Django admin.

runserver starts Daphne’s ASGI server (“Starting ASGI/Daphne development server”), which serves the pages and the live notification WebSocket together; no extra command is needed.

**Demo accounts** (created by `seed_dev_data`):
- `demo_gamer` (Gamer)
- `demo_developer` (Developer)
- `demo_admin` (Admin panel; created by `seed_admin_demo`, which also creates the two above)

No password is stored in the code. Set `DEMO_PASSWORD` in your `.env` to choose one for local
use; otherwise a random password is generated and shown once when the accounts are created.
Existing accounts keep their password when you re-run a seed command. Both seed commands
refuse to run with `DJANGO_DEBUG` off; to seed a production database on purpose, add
`--allow-production`, and every new account gets a random password (`DEMO_PASSWORD` is ignored).

## Configuration and Environment Setup

Settings are read from environment variables, loaded from a `.env` file in the repository
root. Create it once from the template:

```bash
cp .env.example .env
```

`DJANGO_DEBUG` is **off** unless `.env` turns it on (the template does). With debug off the
app refuses to start without a real `DJANGO_SECRET_KEY`, so a production run can never sign
sessions with the public placeholder key. Generate a key with
`python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"`.
On a deployed server, set the variables below instead of editing code.

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_SECRET_KEY` | none (dev placeholder only when debug is on) | Django secret key; required when `DJANGO_DEBUG` is off |
| `DJANGO_DEBUG` | `False` | Debug mode; `.env.example` sets `True` for local development |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma-separated allowed hosts |
| `DB_ENGINE` | (postgres) | Set to `sqlite` to use a local SQLite file instead of Postgres |
| `DB_NAME` | `til_db` | Database name |
| `DB_USER` | `til_user` | Database user |
| `DB_PASSWORD` | `til_dev_password` | Database password |
| `DB_HOST` | `127.0.0.1` | Database host |
| `DB_PORT` | `5432` | Database port |
| `LOGIN_MAX_FAILURES` | `5` | Failed sign-ins allowed for one username/source pair per window |
| `LOGIN_IP_MAX_FAILURES` | `50` | Failed sign-ins allowed across all usernames from one source IP per window |
| `LOGIN_FAILURE_WINDOW_SECONDS` | `900` | Failed sign-in counting window |
| `LOGIN_LOCKOUT_SECONDS` | `900` | Lock duration after reaching the limit |
| `REGISTER_IP_MAX_REQUESTS` | `5` | Registration requests allowed from one IP per window |
| `PASSWORD_RESET_IP_MAX_REQUESTS` | `5` | Password-reset requests allowed from one IP per window |
| `REQUEST_LIMIT_WINDOW_SECONDS` | `3600` | Window for the registration and password-reset limits |
| `SESSION_COOKIE_AGE` | `1800` | Inactivity timeout for authenticated sessions, in seconds |
| `SESSION_SAVE_EVERY_REQUEST` | `True` | Refresh session expiry after each request |
| `SESSION_EXPIRE_AT_BROWSER_CLOSE` | `True` | Discard the session cookie when the browser closes |
| `EMAIL_BACKEND` | SMTP when `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` are set, otherwise console | Optional override of the email backend |
| `DEFAULT_FROM_EMAIL` | `TIL Store <EMAIL_HOST_USER>` (or `no-reply@til-store.local`) | Sender for verification codes and reset links |
| `EMAIL_HOST` | `smtp.gmail.com` | SMTP server hostname |
| `EMAIL_PORT` | `587` | SMTP server port |
| `EMAIL_HOST_USER` | empty | SMTP account username |
| `EMAIL_HOST_PASSWORD` | empty | SMTP account password or API key |
| `EMAIL_USE_TLS` | `True` | Enable STARTTLS for SMTP delivery |
| `EMAIL_USE_SSL` | `False` | Enable implicit TLS instead of STARTTLS |
| `EMAIL_TIMEOUT` | `10` | SMTP connection timeout in seconds |
| `EMAIL_OTP_TTL_SECONDS` | `600` | Lifetime of an email verification code |
| `EMAIL_OTP_MAX_ATTEMPTS` | `5` | Incorrect codes allowed before a challenge is invalidated |
| `EXCHANGE_RATE_API_URL` | `https://api.frankfurter.dev/v1/latest` | External exchange-rate API (no key needed) |
| `EXCHANGE_RATE_CACHE_SECONDS` | `3600` | How long fetched rates are cached |
| `GAME_FILE_MAX_BYTES` | `209715200` | Largest game file upload in bytes (200 MB) |
| `STRIPE_SECRET_KEY` | empty | Stripe test-mode secret key; blank runs in mock mode (fake charge) |
| `STRIPE_PUBLISHABLE_KEY` | empty | Stripe test-mode publishable key; sent to the browser for the card form |

### Card payments (Stripe)

Leave `STRIPE_SECRET_KEY` and `STRIPE_PUBLISHABLE_KEY` blank and the app runs in mock mode:
cart checkout and buy now fall back to a fake charge, so it works straight after cloning with
no keys. Fill in the test-mode keys from the Stripe dashboard to use the real card form, and
pay with the test card **4242 4242 4242 4242**, any future expiry and any CVC. With `DJANGO_DEBUG`
off the app refuses to start without a secret key, so mock mode can never run in production.

### Sending real email (MFA codes, verification, password reset)

Without SMTP credentials the six-digit codes and reset links are printed in the terminal
running `runserver`, so the app works straight after cloning. To deliver real email with
Gmail:

1. Turn on 2-Step Verification for the Google account that will send the email.
2. Create an app password at https://myaccount.google.com/apppasswords.
3. In `.env` set `EMAIL_HOST_USER=<that Gmail address>` and
   `EMAIL_HOST_PASSWORD=<the 16-character app password, no spaces>`. The defaults
   (`smtp.gmail.com`, port 587, TLS) already match Gmail.
4. Restart the server and send yourself a test message:
   `python manage.py sendtestemail you@example.com`.

Other providers work the same way: set `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS` or
`EMAIL_USE_SSL`, and the account credentials. If delivery fails, sign-in shows a
"could not send a verification code" message (HTTP 503) and the unused code is discarded.
Never commit `.env`.

Quick run without Postgres (e.g. for tests):

```bash
DB_ENGINE=sqlite python manage.py migrate
DB_ENGINE=sqlite python manage.py test
```

## Data Model

Custom `User` (Gamer / Developer roles) plus: `Category`, `Game`, `Order`, `Transaction`,
`Library`, `RefundRequest`, `Cart`, `CartItem`, `AdminAction` (the admin panel's activity log)
and `GameTakedown`. Relationships include one-to-one (`Order` and `Transaction`, `Order` and
`RefundRequest`, `User` and `Cart`, `Game` and `GameTakedown`), one-to-many (`Developer` to
`Game`, `User` to `Order`, admin `User` to `AdminAction`, `User` to `Notification`), and many-to-many (`Game` and
`Category`). See `til_project/backend/models.py`.

## API Documentation

Base URL: `http://127.0.0.1:8000/`. Store and currency endpoints live under `/api/`;
the implemented authentication endpoints are listed below. APIs accept and return
JSON and use HTTP status codes with DRF-style error bodies. Authentication is
session-based (Django `SessionAuthentication`).

### Authentication

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| POST | `/api/auth/register/` | none | Register (`username`, `email`, `display_name`, `role`, `password`); returns an MFA challenge |
| POST | `/api/auth/login/` | none | Validate username/password and return an MFA challenge |
| POST | `/api/auth/login/verify/` | none | Complete sign-in with `challenge_id` and the emailed six-digit `code` |
| POST | `/api/auth/password-reset/` | none | Request a reset link with `email`; always returns the same acknowledgement |
| POST | `/api/auth/password-reset/confirm/` | none | Set a new password with `uid`, `token`, and `new_password` |
| POST | `/api/auth/logout/` | required | Log out, invalidates the session |
| GET | `/api/auth/me/` | required | Current user profile |

Example:

```bash
curl -X POST http://127.0.0.1:8000/api/auth/register/ \
  -H "Content-Type: application/json" \
  -d '{"username":"alice","email":"a@example.com","display_name":"Alice","role":"gamer","password":"StrongPass123!"}'
```

Registration and login return `mfa_required`, a UUID `challenge_id`, and an
`expires_in` duration. In local development the email is printed in the server
console; submit its code with the challenge ID to `/api/auth/login/verify/`.
The authenticated session is created only after that second step succeeds.
Password reset links are single-use and do not reveal whether an email address
belongs to an account.

For real email delivery, set `EMAIL_BACKEND` to
`django.core.mail.backends.smtp.EmailBackend` and configure the SMTP variables
above with credentials from your chosen provider. Never commit those credentials.

Repeated failed sign-ins are limited for both the browser form and API. The
limit is evaluated against the source address and an anonymised
username/source pair. A locked request receives `429 Too Many Requests` and a
`Retry-After` header; a successful sign-in clears prior failures for that key.
The broader IP counter defaults to 50 failures per window, allowing several
people on one Wi-Fi network to make mistakes without locking each other out.
It remains in place so a valid account cannot reset protection while other
accounts are being guessed.

## Security measures

The authentication work includes the rubric's simple and advanced
security measures. All of them are enforced on the server.

1. **Simple — password complexity:** Django's validators (minimum 8 characters,
   not similar to the username/email, not a common password, not all digits)
   plus `backend/validators.py`, which requires an uppercase letter, a lowercase
   letter, a digit and a symbol. They run on browser and API registration and on
   both password reset flows; the register page lists the rules and shows the
   server's message when a password is rejected.
2. **Simple — rate limiting and account lockout:** failed logins are tracked
   transactionally for both IP and anonymised username/IP scopes. Repeated
   failures trigger a timed lock and `Retry-After` response consistently on
   browser and API sign-in. Registration and password-reset requests are also
   limited per IP (5 per hour by default) and return HTTP 429 with
   `Retry-After` and a message saying when to try again. Raw usernames and IP
   addresses are not stored, only keyed hashes (`backend/security.py`).
3. **Simple — session timeout:** sessions expire after 30 minutes of inactivity
   and when the browser closes (see the session variables above).
4. **Simple — email verification:** new accounts start with
   `email_verified=False`. The first code we email proves the user owns the
   address and sets it to `True`; no session exists before that. The email
   says "Verify your TIL Store email address" until the address is verified,
   then "Your TIL Store sign-in code".
5. **Advanced — email OTP multi-factor authentication:** a correct password
   creates a short-lived, single-use six-digit challenge emailed (plain text
   and HTML) to the account address over SMTP. Codes are stored only as keyed
   hashes, verified server-side, expire after ten minutes, and are invalidated
   after five wrong attempts or successful use. No authenticated session exists
   until verification passes.

Additional defence-in-depth controls are enabled: every response receives a
restrictive Content Security Policy plus `Referrer-Policy` and
`Permissions-Policy` headers. Setting `DJANGO_DEBUG=False` enables HTTPS
redirects, one-year HSTS, and Secure session/CSRF cookies, and requires a real
`DJANGO_SECRET_KEY`. Session cookies are HttpOnly and SameSite in every
environment.

Forms include CSRF tokens (AJAX requests send `X-CSRFToken`), and logout is
POST-only. Run `python manage.py check --deploy` with production environment
values before deployment.

### Currency (External API)

Prices are stored in AUD. The site converts them for display using the
[Frankfurter API](https://frankfurter.dev), which publishes the European Central Bank's
daily reference rates. **No API key or secret is required.** The server calls
Frankfurter (never the browser), caches the result for `EXCHANGE_RATE_CACHE_SECONDS`, and
keeps the last good copy for 7 days so a Frankfurter outage still serves slightly old
rates. The cache is Django's database cache (table `til_cache`), so every server process
shares one copy and it survives restarts; `migrate` creates the table automatically.
Supported: AUD, USD, EUR, GBP, JPY, CNY, NZD, CAD.

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| GET | `/api/currency/rates/` | none | AUD-based rates; `503` if unavailable and nothing cached |

```json
// GET /api/currency/rates/
{ "base": "AUD", "date": "2026-09-25",
  "rates": { "AUD": "1", "USD": "0.70302", "EUR": "0.61652", "JPY": "110.79", "...": "..." },
  "supported": ["AUD", "USD", "EUR", "GBP", "JPY", "CNY", "NZD", "CAD"] }
```

Backend code can call `backend.currency.convert(amount, "USD")` to get a correctly
rounded `Decimal` (JPY has no decimals).

**Frontend:** the header has a currency picker. Signed in, it saves the choice to the
user's `preferred_currency` (`PATCH /api/profile/`), so new orders are priced in it too;
signed out, the choice is only remembered in `localStorage`. Any
template or AJAX-rendered markup can show a converted price by marking the AUD amount:

```html
<span data-price="{{ game.price }}">A${{ game.price }}</span>
```

`static/backend/js/currency.js` rewrites these automatically, including elements added
later by AJAX; `TILCurrency.format(audAmount)` is available for JS-built strings. The
tooltip shows the listed AUD price.

### Developer game management

Used by the `/developer/games/` page (`static/backend/js/developer.js`). Create and edit
use `multipart/form-data` because they carry the cover image and game file.

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| GET | `/api/developer/games/` | developer | The caller's games, drafts included |
| POST | `/api/games/` | developer | Create a game: `title`, `description`, `price`, `category_ids` (one or more), `cover_image`, `game_file`, optional `is_published` |
| PATCH | `/api/games/{id}/` | developer, owner | Edit any subset of the create fields; omit a file to keep the current one. `{"is_published": true}` publishes |
| DELETE | `/api/games/{id}/` | developer, owner | Delete the game |

`price` must be 0 or more (0 means a free game); a negative price returns `400`.
`game_file` must be a real `.zip` archive (the server checks the content, not only the
name) of at most `GAME_FILE_MAX_BYTES` (default 200 MB); anything else returns `400`.
`game_file` is write-only: it is never included in API responses. Game files are stored
in `til_project/private_media/` (`PRIVATE_MEDIA_ROOT`), outside `MEDIA_ROOT`, so no
`/media/` URL serves them; the only way to get one is the owner-only library download
below. When deploying, do not point the web server at `private_media/`.

```bash
curl -X POST http://127.0.0.1:8000/api/games/ -b cookies.txt -H "X-CSRFToken: <token>" \
  -F title="Star Runner" -F description="Space racing." -F price=12.50 \
  -F category_ids=1 -F cover_image=@cover.png -F game_file=@build.zip
```

### Library and downloads

Used by the `/library/` page (`static/backend/js/library.js`). A game is added to the
caller's library when an order for it is paid (`POST /api/orders/{id}/pay/`).

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| GET | `/api/library/` | required | Games the caller owns, newest first |
| GET | `/api/library/{game_id}/download/` | required, owner | Downloads the game file as an attachment |

```json
// GET /api/library/
[{ "game": { "id": 12, "title": "Maze Run", "description": "...", "price": "9.99",
             "cover_image": "http://127.0.0.1:8000/media/cover_images/maze.png",
             "developer_name": "Studio", "categories": [{ "id": 1, "name": "Puzzle" }] },
   "acquired_at": "2026-10-06T09:30:00Z",
   "download_url": "/api/library/12/download/" }]
```

`download_url` is `null` if the developer has not uploaded a file. The download returns
`404` with a `detail` message when the caller does not own the game (it does not reveal
whether the game exists), when no file was uploaded, or when the file is missing from
storage; `403` when signed out.

### Cart

Used by the `/cart/` page (`static/backend/js/cart.js`) and the "Add to cart" button on
game pages (`static/backend/js/game_details.js`).

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| GET | `/api/cart/items/` | required | The caller's cart, newest first, with each game's details |
| POST | `/api/cart/items/` | required | Add a published game: `{"game_id": 12}`. `400` if it is already in the cart or owned |
| DELETE | `/api/cart/items/{id}/` | required | Remove one item |
| POST | `/api/cart/items/checkout/` | required | Pay for the whole cart in one charge, in the caller's preferred currency. `201` with one order per game; `409` if some games were owned or unpublished meanwhile (they are removed, check out again); `402` if payment fails; `400` if the cart is empty |

### Profile and settings

Used by the `/profile/` settings page (`static/backend/js/profile.js`, linked from the
user's name in the header) and by the header currency picker. `PATCH` accepts JSON, or `multipart/form-data` when uploading a picture.

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| GET | `/api/profile/` | required | The caller's profile |
| PATCH | `/api/profile/` | required | Update `display_name`, `preferred_currency` (one of the supported currencies), `profile_image` (an image up to 5 MB), or send `remove_profile_image=true` |

`username`, `email` and `role` are read-only. An unsupported currency, a blank display name,
or a file that is not an image returns `400`.

```json
// PATCH /api/profile/  { "preferred_currency": "USD" }
{ "id": 7, "username": "alice", "email": "a@example.com", "role": "gamer",
  "display_name": "Alice", "preferred_currency": "USD", "profile_image": null }
```

### Admin panel

A user-facing panel for site admins, separate from Django's built-in `/admin/`. Admins can
review refund requests, take games down (and restore them), and deactivate or reactivate
accounts. Every action is recorded in an activity log with an optional reason.

**Access:** accounts in the `Admins` group. This can't be chosen at registration; a developer
grants it from the command line:

```bash
python manage.py make_admin <username>            # grant
python manage.py make_admin <username> --remove   # revoke
```

**Demo data:** `python manage.py seed_admin_demo` creates `demo_admin` (password as described
under "Demo accounts" above), two demo games and a pending refund request with a reason. `--reset` puts the
demo data back (pending refund, both games published, demo gamer active); the activity log is
kept. Sign-in uses email MFA, so with the default console email backend the 6-digit code is
printed in the `runserver` terminal.

**Page:** `/admin-panel/` (admins only; others get 403, signed-out users are sent to sign in).

**Code:** `backend/admin_panel.py` (actions, serializers and views), `AdminAction` and
`GameTakedown` in `backend/models.py` (migration `0007_admin_panel`), `IsAdmin` in
`backend/permissions.py`, the page in `templates/backend/admin_panel.html` with
`static/backend/js/admin_panel.js` and `admin_panel.css`, tests in `backend/test_admin_panel.py`.

**Refunds:** gamers request a refund with `POST /api/orders/{id}/refund/` (optional
`{"reason": "..."}`), usually from the My orders page (`/orders/`, `static/backend/js/orders.js`),
and see their own requests at `GET /api/refunds/`. `GET /api/orders/` (the page's purchase
history) includes each order's `game_title`, `game_cover` and `refund` (status and reason, or
`null`). Approving and rejecting happens only in the admin panel.
Approving pays the order amount back through Stripe (`payments.refund_payment`), sets the order
to `refunded` and the request to `completed`, and removes the game from the gamer's library.
If Stripe rejects the refund, nothing changes and the admin sees an error.

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/admin-panel/summary/` | Counts for the tab badges |
| GET | `/api/admin-panel/refunds/?status=requested` | Refund requests, with the gamer's reason (`requested`, `completed`, `rejected` or `all`) |
| POST | `/api/admin-panel/refunds/<id>/approve/` | Refund through Stripe and remove the game from the gamer's library |
| POST | `/api/admin-panel/refunds/<id>/reject/` | Reject; the gamer keeps the game |
| GET | `/api/admin-panel/games/?search=` | All games including drafts, with `taken_down` and `takedown_reason` |
| POST | `/api/admin-panel/games/<id>/take-down/` | Remove a game from the store; the developer can't republish it |
| POST | `/api/admin-panel/games/<id>/restore/` | Lift a take-down; the game stays unpublished until the developer publishes it |
| GET | `/api/admin-panel/users/?search=` | Accounts, with `protected_reason` for ones the admin can't change |
| POST | `/api/admin-panel/users/<id>/deactivate/` | Deactivate (signs the user out) |
| POST | `/api/admin-panel/users/<id>/reactivate/` | Reactivate |
| GET | `/api/admin-panel/activity/` | The 50 most recent admin actions |

All endpoints require an admin session. POST bodies take an optional `{"reason": "..."}`
(max 500 characters). An action that doesn't fit the item's current state (for example
approving a refund twice, or deactivating another admin) returns `409` with a `detail` message.
A refund that Stripe rejects returns `502` and changes nothing.

```json
// POST /api/admin-panel/refunds/1/approve/   {"reason": "Crashes on launch"}
{
  "id": 1, "status": "completed", "status_display": "Completed",
  "requested_at": "2026-10-22T05:01:43Z", "resolved_at": "2026-10-22T05:03:10Z",
  "order_id": 1, "gamer": "demo_gamer", "game_title": "Lantern Drift",
  "amount": "9.99", "currency": "AUD", "gamer_reason": "Bought it by mistake."
}
```
### Live notifications (WebSocket)

Signed-in users get a notification bell in the header. Notifications arrive live over a
WebSocket (Django Channels), with an unread count and a short pop-up, and are also saved, so
anything that happened while someone was offline is waiting in the bell next time.

| Who | When | Example |
|---|---|---|
| Gamer | A purchase completes (buy now or cart checkout) | "Lantern Drift is now in your library." |
| Gamer | A refund is approved | "Your refund for Lantern Drift was approved. AUD 9.99 is on its way back." |
| Gamer | A refund is rejected | "Your refund request for Lantern Drift was rejected: *reason*" |
| Developer | Their game is bought | "Tidepool Tactics was just bought (AUD 14.50)." |
| Developer | A purchase of their game is refunded | "A purchase of Tidepool Tactics was refunded (AUD 14.50)." |
| Developer | An admin takes their game down / restores it | "An admin took down Tidepool Tactics: *reason*. ..." |
| Admins | A gamer requests a refund | "@demo_gamer requested a refund for Lantern Drift (AUD 9.99): “*reason*”" |

The reason an admin types when approving, rejecting, taking down or restoring is shared in
the notification (the admin panel's dialog says so). Deactivation reasons stay in the
activity log only.

**How it works:**

- `runserver` runs Daphne (ASGI). `til_project/asgi.py` sends page requests to Django as
  before and WebSocket connections to `backend/consumers.py`. The socket uses the normal
  session cookie (`AuthMiddlewareStack`), and `AllowedHostsOriginValidator` refuses sockets
  opened from other websites.
- `backend/notifications.py`: `notify()` saves a `Notification`, then pushes it to the
  recipient's channel-layer group (`notifications.user.<id>`) **after the database
  transaction commits**, so an action that fails and rolls back (e.g. Stripe refusing a
  refund) never sends anything. The event functions (`purchase_completed`,
  `refund_approved`, ...) are called with one line from `admin_panel.py` and `views.py`.
- The channel layer is Channels' in-memory layer: no Redis to install, but it only works
  within one server process, which is all `runserver` uses. A multi-process deployment would
  switch `CHANNEL_LAYERS` to `channels_redis`.
- Browser side: the bell in `base.html`, `static/backend/js/notifications.js` (reconnects on
  its own if the connection drops) and `static/backend/css/notifications.css`.

**Socket messages** at `ws://<host>/ws/notifications/` (JSON):

| Direction | `type` | Contents |
|---|---|---|
| Server to browser | `snapshot` | Sent on connect: `unread` count and the 20 most recent `notifications` |
| Server to browser | `notification` | A new `notification` (`id`, `kind`, `message`, `link`, `is_read`, `created_at`) and the new `unread` count |
| Server to browser | `unread` | The new `unread` count after a mark-as-read |
| Server to browser | `error` | `detail` for an unknown or malformed message |
| Browser to server | `mark_read` | `{"type": "mark_read", "id": 12}` (only the user's own notifications) |
| Browser to server | `mark_all_read` | `{"type": "mark_all_read"}` |

Tests: `backend/test_notifications.py` (the messages for each event, nothing sent on
rollback, and the socket itself through the real ASGI app: refusing signed-out users,
deactivated users and other origins, live delivery, and mark-as-read).

### Production server (uWSGI, Daphne, nginx)

The server keeps the project in `/srv/til-store` with its virtualenv in `/srv/til-store/.venv`.
uWSGI only speaks WSGI, so it can't hold WebSocket connections, and the work is split:

- **uWSGI** serves every page and API request (`deploy/uwsgi.ini`, run by `deploy/uwsgi.service`).
- **Daphne** serves only `/ws/notifications/`, the notification bell (`deploy/daphne.service`).
- **Redis** carries notifications between them. A notification is created inside a uWSGI
  worker (for example when an admin approves a refund) but the browser's socket is held by
  Daphne, a different process, so the in-memory channel layer used locally can't deliver it.
- **nginx** (`deploy/nginx-site.conf`) serves `/static/` and `/media/` straight from disk,
  sends `/ws/` to Daphne and everything else to uWSGI, and handles HTTPS once certbot has run.
  `deploy/nginx-websocket.conf` is the same `/ws/` block on its own.

The two service files run as `ubuntu` (uWSGI with the `www-data` group, so nginx can use its
socket). Change `User=` if the account that owns `/srv/til-store` and its `.env` is different.

Setup on the server (with the virtualenv created and `pip install -r til_project/requirements.txt uwsgi` done):

```bash
sudo apt install redis-server            # binds to 127.0.0.1 only by default; don't open its port
sudo systemctl enable --now redis-server
sudo cp deploy/uwsgi.service deploy/daphne.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now uwsgi daphne
sudo cp deploy/nginx-site.conf /etc/nginx/sites-available/til-store   # set YOUR_DOMAIN first
sudo ln -s /etc/nginx/sites-available/til-store /etc/nginx/sites-enabled/til-store
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d YOUR_DOMAIN
```

Environment (`/srv/til-store/.env`, mode 600): `REDIS_URL=redis://127.0.0.1:6379/0` (the app
refuses to start with `DJANGO_DEBUG` off without it), `DJANGO_ALLOWED_HOSTS` with the site's
domain (the WebSocket origin check uses it), `DJANGO_CSRF_TRUSTED_ORIGINS=https://YOUR_DOMAIN`,
and `DJANGO_BEHIND_HTTPS_PROXY=True` (nginx always sets `X-Forwarded-Proto` itself, on both
routes). Every service starts again on reboot through systemd.

After pulling new code: install any new requirements, run `migrate` as `til_owner` (then re-run
the grant block in `til_project/deploy/db_user.sql`), run `collectstatic`, and
`sudo systemctl restart uwsgi daphne`. Restart them after any `.env` change too.

### Storefront, Purchases

_TODO: documented here as each epic (#64, #77) is implemented, with
list/detail/create/update/delete endpoints, request/response examples, and auth requirements._

## Usage

- App: http://127.0.0.1:8000/
- Django admin: http://127.0.0.1:8000/admin/ (developer tool)
- Admin panel: http://127.0.0.1:8000/admin-panel/ (accounts in the Admins group, see "Admin panel" above)

### Browser routes

| Route | Purpose |
|---|---|
| `/` | Home page and role-aware navigation |
| `/register/` | Browser registration |
| `/login/` | Browser sign in |
| `/login/verify/` | Email OTP verification after password validation |
| `/password-reset/` | Request a password reset link |
| `/password-reset/<uid>/<token>/` | Choose a new password from a valid link |
| `/logout/` | Browser sign out (POST) |
| `/developer/games/` | Developer game management: add, edit, publish/unpublish, delete (developers only) |
| `/library/` | My library: owned games with download links (signed in) |
| `/cart/` | Cart: remove games and check out the whole cart in one payment (signed in) |
| `/orders/` | My orders: purchase history and refund requests (signed in) |
| `/profile/` | Settings: display name, profile picture, preferred currency (signed in) |
| `/admin-panel/` | Admin panel: refunds, game takedowns, account suspension, activity log (admins only) |

## Testing

```bash
DB_ENGINE=sqlite python manage.py test
```

_Coverage target ~85% on `views.py` / `models.py` (see #117, #101)._

## Known Issues / TODO

- Auth is session-based; session vs. token-based auth (JWT) still to be decided (#58).

## Project layout and workflow

Application code lives in `til_project/backend/`. Templates and static assets
are scoped under the `backend` namespace. Keep authorization checks on the
server; hiding a link in role-aware navigation is only a user-interface aid.

Create a feature branch from `main`, add tests for behavior changes, and open a
pull request. Do not commit `.env`, virtual environments, uploaded media, or
database files.

## Team

Group project built by a team of five, published with the team's consent.

## Acknowledgements
The pixel-art background image used on our homepage was sourced from [Wallpaper Cave](https://wallpapercave.com/purple-pixel-art-wallpapers), where it is attributed to a user named "caveman". We acknowledge and credit the original artist for their work.