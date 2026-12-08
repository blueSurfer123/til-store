# TIL Store API Contract

ELEC3609 Group 5 (Fri-13-16-05)

> Follows the course API-contract template. Auth endpoints are **Implemented**;
> everything else is **Proposed** and open to change. Update this doc as endpoints land.

## Change Log

| Date | Note |
| ---: | :--- |
| 9 Sep 2026 | Initial draft. Conventions, auth endpoints, and proposed MVP endpoints. |

## Conventions

- **Base URL:** `http://127.0.0.1:8000/api/v1/` (all endpoints are versioned under `/api/v1/`).
- **Format:** requests and responses are JSON, except file uploads and downloads (see below).
- **Status codes:** standard HTTP status codes (team decision: we do not use a custom
  `error_code` envelope). Success returns the resource JSON directly.
- **Auth:** session based (Django `SessionAuthentication`). Protected endpoints require a
  logged in session; unsafe methods require a valid CSRF token.
- **Errors:** DRF style bodies.
  - `400` validation: `{ "field_name": ["message"], ... }`
  - `401` not authenticated or `403` forbidden: `{ "detail": "..." }`
  - `404` not found: `{ "detail": "Not found." }`
- **File fields:** `POST` and `PATCH` that include `cover_image` or `game_file` use
  `multipart/form-data`. Downloads stream the file with the appropriate content type.
- **Roles:** `gamer` or `developer`. Developer only endpoints return `403` for gamers.

Status legend below: **[Implemented]** exists on `codex/foundation-auth-start`;
**[Proposed]** designed here, not built yet.

## 1. Authentication  [Implemented]

Covers CFR-01, CFR-02, CFR-04, SFR-01, SFR-02, SFR-03.

### 1.1 Register

`POST /api/v1/auth/register/` (auth: none). Creates an account and signs the user in.

**Request**

| Field | Type | Note |
| ---: | :--- | :--- |
| username | string | Required, unique |
| email | string | Required, unique, valid email |
| display_name | string | Required, max 50 |
| role | string | `gamer` or `developer` (default `gamer`) |
| password | string | Required, passes Django validators |

**Response** `201 Created` returns the created user (see User object). `400` on validation error.

```json
// POST /api/v1/auth/register/
{ "username": "alice", "email": "a@example.com", "display_name": "Alice",
  "role": "gamer", "password": "StrongPass123!" }
// 201
{ "id": 7, "username": "alice", "email": "a@example.com",
  "display_name": "Alice", "role": "gamer", "preferred_currency": "AUD" }
```

### 1.2 Login

`POST /api/v1/auth/login/` (auth: none).

| Field | Type | Note |
| ---: | :--- | :--- |
| username | string | Required |
| password | string | Required |

`200 OK` returns the User object; `400` returns `{ "detail": "Invalid username or password." }`.

### 1.3 Logout

`POST /api/v1/auth/logout/` (auth: required). Returns `204 No Content` and invalidates the session.

### 1.4 Current user

`GET /api/v1/auth/me/` (auth: required). `200 OK` returns the User object; `403` if anonymous.

**User object**

| Field | Type |
| ---: | :--- |
| id | number |
| username | string |
| email | string |
| display_name | string |
| role | string |
| preferred_currency | string |

## 2. Profile  [Proposed]

Covers CFR-18, SFR-17.

### 2.1 Update profile

`PATCH /api/v1/profile/` (auth: required). Use `multipart/form-data` when updating the image.

| Field | Type | Note |
| ---: | :--- | :--- |
| display_name | string | Optional |
| profile_image | file | Optional (image) |

`200 OK` returns the updated User object; `400` on validation error.

## 3. Categories  [Proposed]

Supports category filters (CFR-08).

### 3.1 List categories

`GET /api/v1/categories/` (auth: none). `200 OK`.

```json
{ "results": [ { "id": 1, "name": "Action" }, { "id": 2, "name": "Puzzle" } ] }
```

## 4. Storefront and Discovery  [Proposed]

Covers CFR-05, CFR-06, CFR-07, CFR-08, SFR-05.

### 4.1 List published games

`GET /api/v1/games/` (auth: none).

**Query params**

| Param | Type | Note |
| ---: | :--- | :--- |
| search | string | Optional. Matches game title or developer display name |
| category | number | Optional, repeatable. Filter by category id(s) |
| page | number | Optional. Default 1 |

`200 OK` returns only published games.

```json
// GET /api/v1/games/?search=maze&category=2
{ "count": 1, "results": [
  { "id": 12, "title": "Maze Run", "price": "9.99", "currency": "AUD",
    "cover_image": "/media/cover_images/maze.png",
    "developer": "Indie Bob", "categories": ["Puzzle"] } ] }
```

### 4.2 Game detail

`GET /api/v1/games/{id}/` (auth: optional). Includes `owned` when a user is signed in.

`200 OK`; `404` if not found, or not published and not owned by the requester.

```json
{ "id": 12, "title": "Maze Run", "description": "A tricky maze game.",
  "price": "9.99", "currency": "AUD", "cover_image": "/media/cover_images/maze.png",
  "developer": "Indie Bob", "categories": ["Puzzle"],
  "is_published": true, "owned": false }
```

## 5. Developer Game Management  [Proposed]

Covers CFR-13, CFR-14, CFR-15, SFR-10, SFR-11, SFR-15. Developer role required (`403` otherwise);
owner only for edit and publish (`403` if not the owner).

### 5.1 List own listings

`GET /api/v1/developer/games/` (auth: developer). Returns the caller's games (published and drafts).

### 5.2 Create listing

`POST /api/v1/games/` (auth: developer). Use `multipart/form-data`.

| Field | Type | Note |
| ---: | :--- | :--- |
| title | string | Required |
| description | string | Required |
| price | decimal | Required, `>= 0` |
| categories | number[] | Optional category ids |
| cover_image | file | Required, image type |
| game_file | file | Required, accepted type (e.g. `.zip`) |

`201 Created` returns the game; `400` identifies invalid field(s).

### 5.3 Edit listing

`PATCH /api/v1/games/{id}/` (auth: developer and owner). Accepts any subset of the create fields.

### 5.4 Publish and unpublish

`POST /api/v1/games/{id}/publish/` and `POST /api/v1/games/{id}/unpublish/` (auth: developer and owner).
`200 OK` returns the game with updated `is_published`.

> **Open question:** publish and unpublish as sub-actions (above) versus `PATCH {is_published: true}`.
> Sub-actions are more explicit; pick one and keep it consistent.

## 6. Purchases and Payment  [Proposed]

Covers CFR-09, CFR-10, CFR-16, SFR-06, SFR-07, SFR-08.

### 6.1 Create order

`POST /api/v1/orders/` (auth: required). Creates a **pending** order for a game the user does
not already own.

| Field | Type | Note |
| ---: | :--- | :--- |
| game | number | Required, game id |

`201 Created` returns the order with computed `amount_payable` in the user's currency.
`409 Conflict` (or `400`) if the game is already owned (SFR-08).

```json
// POST /api/v1/orders/  { "game": 12 }
// 201
{ "id": 55, "game": 12, "amount_payable": "9.99", "currency": "AUD", "status": "pending" }
```

### 6.2 Pay for an order

`POST /api/v1/orders/{id}/pay/` (auth: required and order owner). Submits the pending order to the
payment provider (mock), records a `Transaction`, and on success grants the game to the library
(atomic, SFR-07).

`200 OK` on success; `402` or `400` on payment failure with the recorded outcome.

```json
// 200
{ "order": { "id": 55, "status": "completed" },
  "transaction": { "outcome": "success", "payment_provider_ref": "mock_abc123" },
  "library_entry": { "game": 12 } }
```

### 6.3 Purchase history

`GET /api/v1/orders/` (auth: required). Returns the caller's orders with title, date, amount, and status (CFR-16).

### 6.4 Order detail

`GET /api/v1/orders/{id}/` (auth: required and owner). `200 OK`; `403` or `404` otherwise.

## 7. Library and Downloads  [Proposed]

Covers CFR-11, CFR-12, SFR-09, SFR-14.

### 7.1 List owned games

`GET /api/v1/library/` (auth: gamer). Returns games the caller owns.

### 7.2 Download owned game

`GET /api/v1/library/{game_id}/download/` (auth: required and owner). Streams the `game_file`
(`200 OK`); `403` if the caller does not own the game. Still works for owned games after the
developer unpublishes (SFR-14).

## 8. Refunds  [Proposed]

Covers CFR-17, SFR-12.

### 8.1 Request refund

`POST /api/v1/orders/{id}/refund/` (auth: required and order owner). Allowed only for a game in the
caller's purchase history. Records a `RefundRequest` with status `requested`.

`201 Created`; `400` if the order is not eligible.

### 8.2 List own refund requests

`GET /api/v1/refunds/` (auth: required). Returns the caller's refund requests and their statuses.

> Refund processing (approve, reverse payment, remove library access) is triggered by an
> admin or moderation action, not by the gamer; see the custom admin panel (#101 area).

## 9. Cart  [Proposed: confirm if in MVP scope]

Models exist (`Cart`, `CartItem`) but the MVP purchase flow is single game. Include only if the
team wants a multi item cart.

| Method | Endpoint | Auth | Purpose |
| ---: | :--- | :--- | :--- |
| GET | `/api/v1/cart/` | required | View the caller's cart |
| POST | `/api/v1/cart/items/` | required | Add a game (`{ "game": id }`) |
| DELETE | `/api/v1/cart/items/{id}/` | required and owner | Remove an item |

## Open questions for the team

- Publish and unpublish: sub-actions versus `PATCH is_published` (see section 5.4).
- Duplicate purchase response: `409 Conflict` versus `400` (see section 6.1).
- Cart: in or out of the MVP (see section 9).
- The auth endpoints currently live at `/api/auth/...` on `codex/foundation-auth-start`; they need
  to move to `/api/v1/auth/...` to match this contract.
