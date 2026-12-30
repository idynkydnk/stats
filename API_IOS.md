# iOS JSON API

Base URL: `https://idynkydnk.pythonanywhere.com`

The website HTML is unchanged. These routes wrap the same Python functions so the iPhone app and the site share `stats.db`.

## Auth

- `POST /api/auth/login` JSON `{username, password}` → `{token, username}`
- `GET /api/me` Bearer → `{username, is_admin, logged_in}`
- `POST /api/auth/logout` Bearer

Send `Authorization: Bearer <token>` on write endpoints. Session cookies still work for the website.

## Public reads

- `GET /api/ai/recaps?page=` — all published recaps; no login required
- `GET /api/years`
- `GET /api/doubles/stats?year=`
- `GET /api/doubles/games?year=&since=` (also `{deleted_ids}`)
- `GET /api/doubles/games/<id>`
- `GET /api/doubles/players/<name>?year=`
- `GET /api/vollis/stats?year=`
- `GET /api/vollis/games?year=&since=`
- `GET /api/vollis/games/<id>`
- `GET /api/vollis/players/<name>?year=`
- `GET /api/other/stats?year=`
- `GET /api/other/game-types`
- `GET /api/other/games?year=&game_name=&since=`
- `GET /api/other/games/<id>`
- `GET /api/other/players/<name>?year=`
- `GET /api/volleyball/stats?year=`
- `GET /api/players`
- `GET /api/search_all_players?q=`

### Prepared standings

The four `/stats` endpoints reuse private server-side JSON results for up to
30 minutes. Authentication, sharing permissions and source selection are
resolved before cache lookup; a hit skips rebuilding the combined database.
Keys separate viewers, selected source databases, endpoint, query filters,
default doubles division, date and calculation-code revision. Responses keep
`Cache-Control: no-store` so HTTP intermediaries cannot reuse private results.

On first use, each source database gets a small `stats_cache_revision` table
and triggers on `games`, `vollis_games`, `other_games` and `players`. Additions,
edits and deletions (including imports and WAL writes) change the revision;
login activity and derived-rating writes do not. Changed sources are calculated
again on the next request. No cache entry is saved if a source changes during
calculation. Read-only or busy sources fall back to database/WAL file revisions.

The shared cache lives in `private_data/stats_cache/responses.db`, or under
`STATS_PRIVATE_DATA_DIR` when set. Flask's `STATS_RESPONSE_CACHE_DIR` config can
override its directory. The directory is private to the server user; storage is
limited to 256 responses of at most 2 MiB each. Unavailable cache storage falls
back to normal calculation. The existing clear-cache action clears these
results across workers too. No iPhone binary update or background job is needed.

## Writes (Bearer)

- Doubles: existing `POST/PUT/DELETE /api/doubles/games`
- Vollis: `POST /api/vollis/games`, `PUT/DELETE /api/vollis/games/<id>`
- Other: `POST /api/other/games`, `PUT/DELETE /api/other/games/<id>`
- `GET/POST /api/tournaments`
- Players: existing `/api/add_player`, `/api/rename_player`, `/api/update_player_info`, `/api/player_photo/<name>/`, `POST /api/player_ai_image/<name>/` (create/remake saved AI character; returns `job_id` or `ai_image_url`), `POST /api/player_ai_image_traits/<name>/` JSON `{phrases: [String]}` (signature look)
- `GET /api/players` includes `photoUrl`, `aiImageUrl`, `aiImageTraits`
- AI: `POST /api/ai/summary`, `GET /api/ai/jobs/<id>`, `GET /api/flyers`, `POST /api/flyers`, `DELETE /api/flyers/<share_id>`
- Existing `/api/generate_and_send_ai_summary/`

## Partner draft tournaments

Open Tournaments under Browse on the website or More on iPhone. The signed-in
organizer can resume a scorecard on either device with an internet connection.
Sharing the schedule exports text with the latest results. The scorecard stays
private. The original `/api/tournaments` endpoints still handle past finishes.

- `GET /api/tournaments/draft` returns the account’s events, any preset lineup
  and an alphabetical `locations` list combining the venue catalog with saved
  game and tournament locations. A custom location or blank is also valid.
- `POST /api/tournaments/draft` accepts `name`, `day` (YYYY-MM-DD), `timezone`,
  `location`, `division`, `buy_in` (whole dollars) and eight distinct `players`.
  In manual mode the first four play on Net 1 in Pool B, the others on Net 2
  in Pool A. With `balanced: true`, list players from strongest to weakest.
  Each pool totals 18 and the server shuffles positions before saving them.
- `GET /api/tournaments/draft/<id>` returns the scorecard. Use its match keys,
  teams and available partner choices. Court numbers can switch in the playoffs.
- To add one doubles game, post `action=add` with the current `version`,
  `winner1`, `winner2`, `loser1`, `loser2`, `winner_score`, `loser_score`, optional
  `comments` and optional `pool` (`A`, `B`, or blank for automatic). The server
  matches the unplayed pairing, applies the tournament date, division and location,
  and returns the updated card with `added_game_id`. Use the next version for
  the next submission. Unmatched or previously scored pairings are rejected.
- `POST /api/tournaments/draft/<id>` requires the current `version` and an
  `action`. Send `score` with `key`, left score `a`, right score `b` and an optional
  `comment`. Send `pick` with team `number` and `partner`. Send `clear` with `key`
  only after confirming removal from doubles stats. The response contains the
  new scorecard. On HTTP 409, refresh before making another change.

Each score and its match link save together. Editing a match updates the
original doubles game. If a pool correction changes draft order, picks reset
until the first semifinal is recorded. From then on, the actual teams remain
together. Clear placement results before reversing a semifinal winner.

All six pool games must finish before the draft. Wins, then point differential,
then a saved random draw determine the order across pools. Three partner picks
leave the fourth pair. After both semifinals and both placement games, the
regular AI recap flow accepts the ten doubles game IDs. The recap includes
the tournament only when the full selection matches the creator’s scorecard.
Published results are a snapshot. Remake the summary after score corrections.

## Admin (Bearer + Kyle / is_admin)

Kyle-only. Login as `kyle`, then send `Authorization: Bearer <token>`.

`GET /api/admin` asks what you want to see and returns a topic menu:

```json
{
  "ask": "What do you want to see?",
  "topics": [
    {"id": "everything", "label": "Everything", "path": "/api/admin/activity"},
    {"id": "games", "label": "Recent games", "path": "/api/admin/games"},
    {"id": "logins", "label": "Logins", "path": "/api/admin/logins"},
    {"id": "summaries", "label": "AI summary links", "path": "/api/admin/recaps"}
  ],
  "hint": "Pass topic=games, topic=logins, topic=summaries, or topic=everything to fetch that list in this response."
}
```

Add `?topic=games` (or `logins`, `summaries`, `everything`, `flyers`, `jobs`, `users`, `overview`) to get that list in the same response.

- `GET /api/admin` — topic menu (`?topic=` fetches one)
- `GET /api/admin/overview` — counts, latest game, users, recent shares (also includes the topic menu)
- `GET /api/admin/games?page=&kind=` — recent doubles / vollis / other games (`kind=doubles|vollis|other`)
- `GET /api/admin/logins?page=&username=` — web and iPhone sign-ins (`source`, `ip`)
- `GET /api/admin/activity?page=&q=&username=&action=` — every logged action
- `GET /api/admin/activity/<id>` — one activity row with before/after snapshots
- `GET /api/admin/recaps?page=&username=` — AI summary / recap share links (`share_url`)
- `GET /api/admin/flyers?page=&username=`
- `GET /api/admin/jobs?page=&job_type=&username=&status=`
- `GET /api/admin/users` — site accounts, last login, last seen
- `POST /api/admin/undo/<id>`
- `POST /api/admin/users`
- `POST /api/admin/users/reset_password`
- `POST /api/admin/users/toggle_active`
- `POST /api/admin/backup`
- `POST /api/admin/clear_cache`
- `POST /api/admin/test_email`
