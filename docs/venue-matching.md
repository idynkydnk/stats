# Game location suggestions

The website and iPhone app share the same `game_locations.json` catalog. With
permission, a new game can request one position. For two hours after saving a
new game, the next entry reuses that choice, including a town or no location,
without another lookup or confirmation. Saving another new game restarts the
two hours from the time of the save, even when entering a game played earlier.
The website uses the current account and browser session with auto-fill on.
The iPhone uses the current account's last game saved on that phone, even offline.
Manual edits and clearing the field cancel the lookup. Existing games require
**Use my location**.

With accuracy of 50 meters or better, the device checks the distance to each
public court rectangle. It picks the nearest edge within 75 meters. A point
inside a rectangle has distance zero. Public court bounds are stored in
south, west, north, east order in degrees.

## Neighborhood suggestions

The Oasis uses a fixed 0.01° by 0.01° grid square, about 1 km across in
Dunedin. Store only its four grid edges in `neighborhood`, in the same order
as court bounds. Round the south and west edges down to hundredths of a
degree and add 0.01° for the north and east edges. Never center a box on
a home. Both catalogs are public, so the general area is visible.

For a reading with accuracy of 150 meters or better, the device checks the
square locally after public courts. South and west edges are inclusive.
An area match is marked as approximate and skips both remote lookups.
Keep these venues out of the private index.

## Private venues with closer matching

For closer matching, use only a broad town-sized `lookupArea` and the
display name in the catalogs. Never add a private street address, precise
coordinates, or matching cells to the catalog, tests, logs, or a commit.

If neither local check matches, accuracy is 50 meters or better and the
device is in a lookup area, it sends one
cell code in a signed-in POST to `/api/game-location/nearby`. The device and
server use `floor(degrees * 5000)` for both axes, including negative longitude.
The code is a SHA-256 digest of `stats-venue-v1/<latitude cell>/<longitude cell>`.
These codes can identify approximate locations. Treat them as private. The
endpoint returns only a registered name or null. A miss, timeout, or missing
configuration leaves the ordinary Apple or Photon lookup available.

Use `nearby_venues.make_index` offline with a mapping of display names to
verified latitude and longitude pairs. It assigns cells whose centers are
within 45 meters to the nearest registered point. Keep the complete mapping
of cell codes to names in the ignored `private_data/venue_cells.json` file.
When adding a separate town, preserve the other towns’ entries. Rebuild any
overlapping areas together. Check a sample at each venue and one outside it.

The deployment reads the complete index from the `STATS_VENUE_CELLS` Actions
secret. Update it using standard input from the private file. The deployment
validates the catalog names, uploads changed data outside static assets and
checks the saved content. An absent secret leaves the hosted copy in place.
An explicit empty JSON object clears the index.

## Swanson and new public court pins

Swanson Beach Volleyball Complex in San Luis Obispo uses the sand area beside
Mott and the aquatic center. The boundaries come from OpenStreetMap way
206420947. The separate sand courts southwest of it are outside the match.
https://gopoly.com/facilities/swanson-beach-volleyball-complex/11

A signed location review may carry an explicitly confirmed public facility pin.
Store it with the successful game edit. A retry cannot move an existing pin.
The public court list at /api/game-location/public-courts includes only mapped
public venues. Web forms include these pins and mobile can fetch them without
sending user coordinates. Use the normal accuracy and distance checks for
single points. A town, state, historical game, or private label alone never
creates a pin. Leave the private matching system separate.
