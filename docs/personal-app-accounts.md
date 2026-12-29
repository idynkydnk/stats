# Personal iPhone accounts

Every non-Kyle account owns a separate game database. New accounts start empty;
existing accounts are migrated by `entered_by`, never by player participation or
last editor. Missing or unknown entry ownership remains with KT Stats. Passwords,
usernames, active status, and sign-in tokens remain in the identity database.
Legacy tournament summaries are outside this migration. Beach doubles scorecards
live alongside their organizer's games. A scorecard stays private until the
organizer chooses **Share live link** and **Create live link**. Anyone with the
link can follow the schedule, scores, draft, standings and results in a browser.
The location and player names are visible. Game comments and payments stay private.
**Stop sharing** disables the link, and sharing again generates a new one.

Stats to include changes a browsing preference, never stored game ownership.
Every signed-in user can include KT Stats and other active accounts that share
their stats. Kyle can also include unshared accounts as admin. Personal accounts
appear only while they have at least one saved Doubles, Vollis, or Other game
of their own. Removing the last game hides the account. Blocks, suspensions,
and sharing restrictions still apply before any saved choices are used.
Revoking sharing immediately removes non-admin access through the picker and
combined views. Public visitors see KT Stats unless given a stats link or
viewing one of the two public Florida recaps described below.

New accounts, including Google and Apple sign-ups, start with KT Stats enabled,
other accounts unchecked, and their own sharing off. The original one-time
migration uses `stats_source_group` only for initial defaults, including sharing
when separating existing accounts into personal databases. Membership no longer
determines who can browse shared stats. Restarts preserve saved choices.

Combined views recalculate stats and ratings from the selected game histories.
Games deliberately copied into another account can carry a shared game link.
Each account retains its own copy, while a combined view counts that linked game
once, preferring the viewer's own copy. Independently entered games also count
once when selected accounts record the same teams, scores and game format on
the same calendar day, regardless of the time. Player order, capitalization and
personal comments do not affect matching. Different saved locations do not split an otherwise matching game;
the retained copy keeps its account's location. Matching uses the saved local
game date, including entries with only a date; timezone metadata does not shift
it to another day. Different calendar days, invalid dates, unknown players and
mismatched results remain separate.
Each match includes at most one entry per account, preserving repeated games in
each history. Explicitly linked history uses only its recorded shared identity.
These rules apply to the temporary combined view, including existing games and
older iPhone builds; no records are deleted from either account. Edits remain
local to each copy; deleting one copy leaves the other account's game intact. The original entrant
credit is preserved. Operator copies use `migrations/copy_tyler_session.py`, which
defaults to a read-only count and requires a verified count before applying a
backed-up, atomic copy. It does not change selected stats sources.
A request-local, data-only snapshot keeps authentication tables out of the view.
External game IDs are namespaced above 2^32 so overlapping personal IDs cannot
collide; external games are read-only in that view, including for Kyle. Saves,
edits, deletes, add-screen lookups, and AI selection stay in the signed-in owner's
database. Authenticated browsing uses selected sources by default, including older app
builds. The updated app sends `X-Stats-Combined: 1` for browsing and
`X-Stats-Owned: 1` for add-screen lookups. Existing signed-in
`X-Stats-Preview: 1` reads also use the user's selected combined view, while
signed-out previews remain KT-only.

## My 2026 in Review

The website and iPhone app open `/2026-in-review/mine/` for the signed-in
account. The page is private, has no share token and ignores browsing filters
and source preferences. The main `/2026-in-review/` follows the selected
sources or a shared stats link. It counts only men's and women's doubles
for the entire page, including the totals, calendar and location highlights.

The personal edition counts every game saved to that account in 2026. For
legacy users who still share the site database, the original entrant identifies
the owner. Uncredited site records belong to KT Stats. When permitted, the
review adds Kyle’s games with the viewer on either side, using the linked
roster name, then the account display name or the usual unique roster match.
Names are compared after normalizing whitespace, capitalization and Unicode.
Names only filter public participation and never select an account database.
The shared game rules above keep the viewer’s copy when both sources have a
result. The monthly list shows the source of each retained game. Personal
records cover only games in which the viewer is named, while the year’s
highlights also include games they recorded for others.

## 2026 recaps by location

The main and personal reviews link to three standalone pages at
`/2026-in-review/gainesville/`, `/2026-in-review/california/` and
`/2026-in-review/the-oasis/`. California follows the main doubles edition.
Gainesville and The Oasis include volleyball games named Coed in doubles.
Each location shows one combined recap, including on older links with a
format filter.
The site resolves duplicate games before filtering by the retained location.
Gainesville includes the city in Florida and its courts, California includes
the whole state, and The Oasis covers the venue in Dunedin. The player table
counts decided games with two named players on each side and four distinct names.

The two Florida recaps include KT Stats and the shared results from Dan and
Tyler even without sign-in. Guest links carry the ordinary KT selection.
Only the two location routes add these accounts, checking sharing, active
status and restrictions before using a cached view. The sharing settings
show a notice to the two account holders. Signed-in viewers also see their
usual authorized sources. Turning KT Stats off elsewhere does not exclude
Kyle here. The recaps use the accounts that recorded the games, regardless
of who played, and leave saved preferences unchanged.

Under **How we counted**, the account breakdown lists the sources checked
and credits only the retained copy. Results are paired one for one, so two
21–18 wins recorded by both accounts count as two games. Revoking
sharing removes the account from the public totals. A signed link explicitly
including a revoked source remains unavailable. An admin view that includes
an unshared account cannot be shared.

## Backup and cloud migration

Stop website and AI writers during migration. Run from the deployed repository:

```sh
python migrations/separate_existing_accounts.py --database /home/Idynkydnk/stats/stats.db
python migrations/separate_existing_accounts.py --database /home/Idynkydnk/stats/stats.db --apply
```

The first command is a read-only ownership report. Applying first creates and
integrity-checks SQLite backups of the identity database and every existing
personal database under `backups/before-personal-databases-*`. Account moves use
attached databases in rollback-journal transactions: inserts, source removals,
and completion markers commit together per account. Conflicting IDs stop that
account's transaction without overwriting games. Re-running skips completed
accounts. Original game IDs, scores, dates, comments, entry ownership, division,
and associated player metadata are retained. Derived rankings are cleared.

Back up `private_data/` (or `STATS_PRIVATE_DATA_DIR`) and uploaded/generated media
alongside the identity database. Never serve personal database files publicly.
Future schema migrations must explicitly cover all existing personal databases;
ordinary requests no longer run schema provisioning on an existing file.

Deploy the backend and run the migration before distributing the updated app.
Verify Kyle's combined totals, each user's owned-only totals, read-only foreign
games, new game writes, source toggles, and sharing revocation before ending
maintenance. For rollback, stop writers, restore the matching backup databases
and backend code together; preserve any games saved after migration separately.

## Google sign-in

Social account display names are saved separately from their stable login keys.
Google names come from verified profile claims and are refreshed on sign-in,
including for existing accounts. Apple names come from the native authorization's
full-name field after token and nonce verification. The iPhone app requests that
field and keeps it in Keychain until sign-in succeeds so a failed request can be
retried. Later sign-ins without a name never clear the saved name. Display names
do not link accounts, change game ownership, or grant roster access. Duplicate
names remain separate accounts. A linked roster name still takes precedence in
the account header. Source lists and shared stats links use the same name rules
for current users too: linked roster name first, then a saved profile name or a
unique roster match. The shared public database always remains “KT Stats”.

If no name was supplied or saved, labels say “Google account” or “Apple account”
instead of exposing the generated login key. Existing Google users get their name
on their next Google sign-in; an Apple name cannot be recovered if the provider
does not supply it again.

The local iPhone project's older Google configuration identifies the OAuth iOS
client below for the matching bundle ID `com.kt.stats`. The code uses this public
client ID and its reversed URL scheme; no Google client secret goes in the app.

`195048170299-63t84plh4cae8a7r5nk70d8l8hkr3t8p.apps.googleusercontent.com`

Before release, confirm that this client still exists in Google Cloud, its iOS
bundle ID is correct, and the consent screen permits the intended users. A real
Google sign-in on a device is still required to verify the external configuration.
To replace it, set `GOOGLE_IOS_CLIENT_ID` on the server and update the corresponding
reversed URL scheme in the app's `Info.plist`. Setting the environment variable
to an empty string disables Google sign-in on the server.

The app uses the system authentication browser with state and PKCE. The server
verifies the Google ID token's signature, issuer, expiry, audience, and verified
email through google-auth, and identifies the account by Google's subject ID.

Reference: [Google's native OAuth flow](https://developers.google.com/identity/protocols/oauth2/native-app).

## Apple sign-in

Enable Sign in with Apple for `com.kt.stats` in the Apple Developer account and
regenerate the app's provisioning profile before a signed device/TestFlight build.
The app entitlement and native Apple button are included. The server expects
`com.kt.stats` as the token audience; `APPLE_IOS_CLIENT_ID` overrides that value
for another bundle ID.

The server issues a ten-minute, single-use nonce and verifies Apple's token
signature with Apple's signing keys, including issuer, audience, expiry, and
nonce. Accounts use Apple's stable subject ID, so Hide My Email is supported.
The native app must also send `authorization_code`. The server exchanges this
single-use code with Apple, verifies the returned identity against the native
subject and nonce, and stores only a Fernet-encrypted refresh token. Tokens,
authorization codes, client secrets, and provider response bodies must not be
logged. Old app builds without the authorization code must be updated.

Configure `APPLE_TEAM_ID`, `APPLE_KEY_ID`, and either `APPLE_PRIVATE_KEY_PATH`
(preferred, a protected server-only `.p8` file) or `APPLE_PRIVATE_KEY` (PEM text).
Generate `APPLE_TOKEN_ENCRYPTION_KEY` once using `Fernet.generate_key()`, keep it
outside Git, and back it up securely. Replacing that key without migrating stored
tokens prevents their decryption. `.env.example` lists the configuration names;
no live Apple credentials are included in the repository.

Account deletion revokes Apple's refresh token before deleting local records.
Apple treats revoking an already-revoked token as successful, so retries are safe.
An older account with no saved token, or a token that cannot be decrypted with the
configured valid encryption key, still deletes successfully. The HTTP 200 response
includes `apple_manual_revocation_required: true` and
`apple_manual_revocation_url: https://support.apple.com/en-us/102571`; the app signs
out and shows Apple's manual disconnection instructions. It does not require
reauthentication to delete the account. Normal deletion returns the flag as false.
Provider/network failures or missing/invalid server configuration return 503 and
leave the local account available for retry. Test initial sign-in,
Hide My Email, cancellation, repeat sign-in, and deletion on a signed device with
the production developer configuration before release. No live-provider test is
implied by the mocked tests. Developer server notifications are not configured by
this change; assess and configure them for the developer account's requirements.

Reference: [Apple user verification](https://developer.apple.com/documentation/signinwithapple/verifying-a-user).
Token lifecycle: [Apple token validation](https://developer.apple.com/documentation/signinwithapplerestapi/generate-and-validate-tokens),
[Apple token revocation](https://developer.apple.com/documentation/signinwithapplerestapi/revoke-tokens).
Missing-token fallback: [Apple TN3194](https://developer.apple.com/documentation/technotes/tn3194-handling-account-deletions-and-revoking-tokens-for-sign-in-with-apple).

## Account deletion and recovery operations

The More menu deletes the personal identity record (including email and names),
private game database and journals, owned player photos and AI character files,
saved recaps and flyers, queued/completed AI job payloads, account activity and
prompt history, authentication tokens and passkeys, email challenges, stats
sharing/preferences, and the matching recap email subscription. Moderation
records lose the account identity and original author-report details. Images
still referenced by another published page remain with that page. Shared games
owned by another person are not this account's private data and are not removed.
Derived server stats response/snapshot caches are discarded. A username hash
remains solely to reserve the deleted name, preventing old signed sessions from
ever referring to a replacement account. It contains no email or profile data.

Web requests and AI workers hold a shared per-account filesystem lock; deletion
requires its exclusive lock. If a save, generation, or recap email is still
finishing, deletion returns HTTP 409 `account_busy` so the person can retry.
Future queued jobs for a deleted or inactive identity fail closed and never fall
back to the public database. Deletion failures are reported rather than claiming
success with a remaining identity. Some media may already have been removed
when a filesystem error requires retrying.

Operator backups and historical process/access logs are outside this cleanup.
Before release, choose and document their retention and erasure process. Restore
backups only during maintenance: reconcile all deletions since the snapshot,
purge restored deleted-account records/media/tokens and derived caches, preserve
the current deletion-name reservations, and verify the account cannot sign in
before serving requests or restarting workers. Restoring an old database alone
would resurrect deleted data and is not a supported recovery procedure.

## Verification

All signed-in accounts can use the website AI recap creation flow, including
the game picker, roster review, style selection, generation, and job progress.
Personal accounts select games from their own database even when their browsing
preferences include other users. Background generation keeps the submitting
account's storage context; job pages and polling retain their ownership checks.

When the creator includes KT Stats, the recap roster and illustration can use
Kyle's pictures for a matching player who has no usable personal photo or AI
character. A personal face photo takes priority over a KT character. Only the
picture paths and face crop are borrowed. Edits, signature looks, contact
details, games, and flyer pictures stay with the creator. Each background job
checks the creator's current source selection and restrictions.

Run `venv/bin/python -m unittest tests.test_personal_recap_creation` to check the
web flow, personal game isolation, synchronous fallback, and job access.

Run `venv/bin/python -m unittest tests.test_private_accounts tests.test_account_lifecycle` for registration,
private storage, account isolation, inactive accounts, cache isolation, Google
verification, and Apple's signature/nonce/audience/replay checks. Provider tests
do not contact live identity providers.

Test two new accounts on devices: save games in each, switch accounts, sign out,
relaunch, and confirm neither account shows the other's games or shared history.
Check password sign-in plus Google and Apple sign-in. The app offers personal
account deletion under More; verify owned files and records disappear, other
accounts remain intact, local sessions are revoked, and Apple authorization is
revoked or the missing-token manual-disconnection instructions are shown.
