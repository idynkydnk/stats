// Distance to the court edge also works for long stretches of beach courts.
function nearbyGameVenue(venues, {latitude, longitude, accuracy}) {
    if (!(accuracy >= 0 && accuracy <= 150)) return;
    const scale = Math.cos(latitude * Math.PI / 180);
    let best, area, nearest = Infinity;
    for (const venue of venues) {
        if (venue.neighborhood) {
            // A whole grid square is one suggestion. A mapped court takes priority.
            const [s,w,n,e] = venue.neighborhood;
            if (latitude >= s && latitude < n && longitude >= w && longitude < e) area = venue;
        }
        if (!venue.bounds || accuracy > 50) continue;
        const [s,w,n,e] = venue.bounds;
        const distance = 111320 * Math.hypot(Math.max(s - latitude, 0, latitude - n),
            Math.max(w - longitude, 0, longitude - e) * scale);
        if (distance <= 75 && distance < nearest) {
            nearest = distance;
            best = venue;
        }
    }
    return best || area;
}

async function privateGameVenue(venues, {latitude, longitude, accuracy}, signal) {
    if (accuracy > 50 || signal.aborted) return;
    // lookupArea covers a whole town. Only the server holds the matching cells.
    const candidates = venues.filter(v => {
        if (!v.lookupArea) return false;
        const [s,w,n,e] = v.lookupArea;
        return latitude >= s && latitude <= n && longitude >= w && longitude <= e;
    });
    if (!candidates.length) return;
    const controller = new AbortController();
    const abort = () => controller.abort();
    signal.addEventListener('abort', abort, {once: true});
    const timeout = setTimeout(abort, 2500);
    try {
        const key = 'stats-venue-v1/' + Math.floor(latitude * 5000) + '/' + Math.floor(longitude * 5000);
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(key));
        const cell = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
        const response = await fetch('/api/game-location/nearby', {
            method: 'POST', signal: controller.signal, cache: 'no-store', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({cell})
        });
        if (!response.ok) return;
        const {place} = await response.json();
        return candidates.find(v => v.place === place);
    } catch {
        // Offline, timed out or signed out. Fall back to the normal town lookup.
    } finally {
        clearTimeout(timeout);
        signal.removeEventListener('abort', abort);
    }
}

function gameLocationLabel(features, coords, venues) {
    const clean = value => String(value || '').replace(/[,\s]+/g, ' ').trim();
    const area = features.map(f => f.properties).find(p => p?.country && (p.city || p.type === 'city'));
    if (!area) return '';
    let town = clean(area.city || area.name);
    if (!town) return '';
    const country = area.countrycode?.toUpperCase() === 'US' || /^United States( of America)?$/i.test(area.country)
        ? 'USA' : clean(area.country);
    const state = clean(area.state);
    const venue = features.find(({geometry, properties: p}) => {
        if (!p?.name || p.city !== town || p.state !== area.state || p.country !== area.country) return false;
        if (!(p.osm_key === 'leisure' && ['pitch', 'park', 'sports_centre', 'stadium', 'sports_hall'].includes(p.osm_value))
            && !(p.osm_key === 'natural' && p.osm_value === 'beach')) return false;
        const [lon, lat] = geometry?.coordinates || [];
        const distance = 111320 * Math.hypot(lat - coords.latitude,
            (lon - coords.longitude) * Math.cos(coords.latitude * Math.PI / 180));
        return coords.accuracy <= 50 && distance <= 60;
    });
    let place = clean(venue?.properties.name);
    if (country === 'USA' && town === 'Clearwater Beach' && state === 'Florida') {
        place ||= town;
        town = 'Clearwater';
    }
    const known = venues.find(v => v.bounds && country === 'USA' && town === v.town && state === v.state
        && [v.place, ...v.aliases].some(name => name.toLowerCase() === place.toLowerCase()));
    return [known?.place || place, town, state, country].filter(Boolean).join(', ');
}

async function lookupGameLocation(coords, venues, signal) {
    const {latitude, longitude, accuracy} = coords;
    if (![latitude, longitude, accuracy].every(Number.isFinite) || Math.abs(latitude) > 90 ||
        Math.abs(longitude) > 180 || accuracy < 0 || accuracy > 150) {
        throw new Error('Inaccurate position');
    }
    const match = nearbyGameVenue(venues, coords) || await privateGameVenue(venues, coords, signal);
    if (signal.aborted) return {};
    if (match) return {
        label: [match.place, match.town, match.state, 'USA'].join(', '),
        approximate: Boolean(match.neighborhood)
    };
    const url = new URL('https://photon.komoot.io/reverse');
    // About 11 m resolution. These coordinates never enter a Stats request or form.
    url.search = new URLSearchParams({lat: latitude.toFixed(4), lon: longitude.toFixed(4),
        lang: 'en', limit: '12', radius: '0.5'});
    const response = await fetch(url, {signal, credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store'});
    if (!response.ok) throw new Error('Map unavailable');
    return {label: gameLocationLabel((await response.json()).features, coords, venues)};
}

(() => {
    const wrap = document.querySelector('.game-location');
    if (!wrap) return;
    const field = wrap.querySelector('input');
    const list = wrap.querySelector('.autocomplete-list');
    const locations = JSON.parse(wrap.dataset.locations);
    const updateClear = () => wrap.classList.toggle('empty', !field.value.trim());
    function show(items) {
        document.querySelectorAll('.autocomplete-list').forEach(other => {
            if (other !== list) other.style.display = 'none';
        });
        list.replaceChildren();
        items.forEach(location => {
            const option = document.createElement('div');
            option.textContent = location;
            option.addEventListener('click', () => {
                field.value = location;
                list.style.display = 'none';
                field.dispatchEvent(new Event('change', {bubbles: true}));
            });
            list.appendChild(option);
        });
        list.style.display = items.length ? 'block' : 'none';
        list.scrollTop = 0;
    }
    field.addEventListener('focus', () => show(locations));
    field.addEventListener('input', () => {
        const query = field.value.trim().toLowerCase();
        show(query ? locations.filter(location => location.toLowerCase().includes(query)) : []);
        updateClear();
    });
    field.addEventListener('change', updateClear);
    wrap.querySelector('.clear-field-btn').addEventListener('click', event => {
        event.preventDefault();
        field.value = '';
        list.style.display = 'none';
        updateClear();
        field.blur();
        field.dispatchEvent(new Event('change', {bubbles: true}));
    });
    document.addEventListener('click', event => {
        if (!wrap.contains(event.target)) list.style.display = 'none';
    });
    updateClear();


    const root = wrap.closest('.game-location-field');
    const status = root.querySelector('.location-status');
    const button = root.querySelector('#location-find');
    const automatic = root.querySelector('#location-auto');
    const venues = JSON.parse(root.dataset.venues);
    const preference = 'stats.location.auto.' + root.dataset.account;
    if (!window.isSecureContext || !navigator.geolocation) {
        status.textContent = 'Location unavailable. Choose a saved place or enter one.';
        return;
    }
    root.querySelector('.location-actions').hidden = false;
    root.querySelector('.location-credit').hidden = false;

    let pending;
    let timeout;
    let applied = '';
    function finish(message = '') {
        pending?.abort();
        pending = null;
        clearTimeout(timeout);
        button.querySelector('span').textContent = automatic?.checked ? 'Refresh' : 'Use my location';
        status.textContent = message;
    }
    function manual() {
        applied = '';
        finish();
    }
    field.addEventListener('input', manual);
    field.addEventListener('change', manual);
    window.addEventListener('pagehide', () => finish());

    function locate() {
        finish();
        const controller = new AbortController();
        const initial = field.value;
        pending = controller;
        const current = () => pending === controller && field.value === initial;
        const failed = error => {
            if (!current()) return;
            finish(error?.code === 1
                ? 'Location access is off. Enter a place or allow location in browser settings.'
                : 'Couldn’t find your location. Try again or choose a place.');
        };
        status.textContent = 'Finding your game location…';
        button.querySelector('span').textContent = 'Cancel';
        timeout = setTimeout(failed, 15000);
        navigator.geolocation.getCurrentPosition(async ({coords}) => {
            if (!current()) return;
            try {
                const {label, approximate} = await lookupGameLocation(coords, venues, controller.signal);
                if (!current()) return;
                if (!label || label.length > field.maxLength) return failed();
                applied = field.value = label;
                list.style.display = 'none';
                updateClear();
                if (approximate) finish('Suggested from your general area. Change it if needed.');
                else finish(label.split(', ').length < 4 ? 'Found the town. No exact venue match.' : label);
            } catch (error) { failed(error); }
        }, failed, {enableHighAccuracy: true, timeout: 10000, maximumAge: 0});
    }

    button.addEventListener('click', () => pending ? finish() : locate());
    // A disappearing form or a quick save must never accept a late result.
    field.form.addEventListener('submit', () => {
        if (pending) finish('Saved location will use the current field.');
    }, true);
    if (automatic) {
        // Remember consent for this account and browser only, never the position.
        try { automatic.checked = localStorage.getItem(preference) !== 'no'; } catch {}
        automatic.addEventListener('change', () => {
            try { localStorage.setItem(preference, automatic.checked ? 'yes' : 'no'); } catch {}
            if (automatic.checked) locate();
            else {
                if (applied && field.value === applied) field.value = '';
                updateClear();
                manual();
            }
        });
        const popup = document.getElementById('saved-game-popup');
        const start = () => { if (automatic.checked && !field.value) locate(); };
        if (popup?.open) popup.addEventListener('close', start, {once: true});
        else start();
    }
})();
