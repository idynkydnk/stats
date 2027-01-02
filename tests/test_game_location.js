// Run without location permissions, networks or a real user's device.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {venues, states} = require('../data/game_locations.json');
const script = fs.readFileSync('static/js/edit-game-location.js', 'utf8');
const park = 'Forest Park, Gainesville, Florida, USA';
const courts = {latitude: 29.63618, longitude: -82.39129, accuracy: 9};
const sample = {latitude: 29.65, longitude: -82.34, accuracy: 9};

function element(fields = {}) {
    return Object.assign(new EventTarget(), {value: '', style: {}, classList: {toggle() {}},
        replaceChildren() {}, appendChild() {}, blur() {}}, fields);
}

function form({edit = false, automatic, value = '', match = null, locations = [], lastGame} = {}) {
    const field = element({value, maxLength: 160, form: element({dataset: {}, requestSubmit() {}})});
    const dialog = element({showModal() { this.open = true; }, querySelector: () => element()});
    const status = element(), clear = element(), toggle = edit ? null : element();
    const button = element({querySelector: () => element()});
    const root = element({dataset: {account: 'test', venues: JSON.stringify(venues), recentGame: JSON.stringify(lastGame)},
        querySelector: name => ({'#location-find': button, '#location-auto': toggle, '.location-status': status,
            '.venue-review': lastGame ? dialog : null})[name] ?? (name === '#location-auto' ? null : element())});
    const list = element({items: [], replaceChildren() { this.items = []; },
        appendChild(item) { this.items.push(item); }});
    const wrap = element({dataset: {locations: JSON.stringify(locations)}, closest: () => root, querySelector: name =>
        ({input: field, '.clear-field-btn': clear, '.autocomplete-list': list})[name] || element()});
    const requests = [], map = [], preferences = [];
    const ctx = {
        Date: {now: () => 0},
        navigator: {geolocation: {getCurrentPosition(ok, fail, options) { requests.push({ok, fail, options}); }}},
        window: element({isSecureContext: true}),
        document: element({querySelector: () => wrap, querySelectorAll: () => [], getElementById: () => null,
            createElement: () => element()}),
        localStorage: {getItem: () => automatic == null ? null : automatic ? 'yes' : 'no', setItem: (...args) => preferences.push(args)},
        Event, AbortController, URL, URLSearchParams, clearTimeout, setTimeout, TextEncoder, crypto: require('node:crypto').webcrypto,
        fetch: async (url, opts) => {
            map.push({url, opts});
            if (url === '/api/game-location/nearby') return {ok:true, json: async () => ({place: await match})};
            return {ok: true, json: async () => ({features: [{properties: {
                name: '123 Main St', housenumber: '123', street: 'Main St', city: 'Tampa',
                state: 'Florida', country: 'United States', countrycode: 'US'
            }}]})};
        }
    };
    vm.runInNewContext(script, ctx);
    return {field, list, status, clear, toggle, button, requests, map, preferences, ctx, dialog};
}

(async function run() {
    const event = (target, type) => target.dispatchEvent(new Event(type));
    const uvs = 'University Village South, Gainesville, Florida, USA';
    const town = 'Gainesville, Florida, USA';
    const save = entry => entry.field.form.dispatchEvent(new Event('submit', {cancelable: true}));
    for (const location of [park, town, '']) {
        const entry = form({lastGame: {location, age: 5400}});
        assert.equal(entry.requests.length, 0);
        assert.equal(entry.field.value, location);
        assert.equal(save(entry), true);
        assert.ok(!entry.dialog.open);
    }
    const lastGame = {location: park, age: 7190};
    const expired = form({lastGame});
    expired.ctx.Date.now = () => 9999;
    assert.equal(save(expired), true);
    expired.ctx.Date.now = () => 10000;
    assert.equal(save(expired), false);
    assert.equal(expired.dialog.open, true);
    const changed = form({lastGame});
    changed.field.value = uvs;
    event(changed.field, 'input');
    assert.equal(save(changed), true);
    changed.field.form.dispatchEvent(new CustomEvent('game-saved', {detail: {location: uvs}}));
    changed.ctx.Date.now = () => 7_199_999;
    assert.equal(changed.field.value, uvs);
    assert.equal(save(changed), true);
    changed.ctx.Date.now = () => 7_200_000;
    assert.equal(save(changed), false);
    const cleared = form({lastGame});
    event(cleared.clear, 'click');
    assert.equal(cleared.field.value, '');
    assert.equal(save(cleared), false);
    const refresh = form({lastGame});
    event(refresh.button, 'click');
    await refresh.requests[0].ok({coords: courts});
    assert.equal(save(refresh), false);
    assert.equal(form({lastGame, automatic: false}).field.value, '');
    assert.equal(form({lastGame, value: 'Old venue', edit: true}).field.value, 'Old venue');
    const {ctx} = form({automatic: false});
    const review = (value, history = []) => ctx.venueReviewChoices(value, history, venues, states);
    const eighth = '8th Street, Hermosa Beach, California, USA';
    const bayhead = 'Bayhead, Largo, Florida, USA';
    const fullList = [eighth, bayhead, park, ...Array.from({length: 40}, (_, i) => 'Club ' + i)];
    const all = form({edit: true, locations: fullList});
    event(all.field, 'focus');
    assert.deepEqual(all.list.items.map(item => item.textContent), fullList);
    for (const query of ['B', 'b', ' b ']) {
        all.field.value = query;
        event(all.field, 'input');
        assert.deepEqual(all.list.items.map(item => item.textContent), [bayhead, eighth, ...fullList.slice(3)]);
    }
    all.field.value = '';
    event(all.field, 'input');
    assert.equal(all.list.items.length, fullList.length);
    event(all.list.items.at(-1), 'click');
    assert.equal(all.field.value, 'Club 39');
    for (const [name, previous] of [
        ['Hermosa Beach Pier', 'Hermosa Beach Pier Courts'],
        ['Manhattan Beach Pier', 'Manhattan Beach Pier Courts'],
        ['Kelly Courts', 'Kelly'],
        ['University Village South', 'University Village South Sand Volleyball'],
        ['University Village South', 'University Village South Sand Volleyball Courts']
    ]) {
        const venue = venues.find(v => v.place === name);
        const label = [name, venue.town, venue.state, 'USA'].join(', ');
        const old = label.replace(name, previous);
        assert.equal(review(old).current, label);
        assert.equal(review(previous).current, label);
        assert.equal(review(venue.town, [old, label]).choices.filter(x => x === label).length, 1);
    }
    const oldEighth = '8th Street Courts, Hermosa Beach, California, USA';
    const picker = form({edit: true, locations: [park, eighth]});
    picker.field.value = '8th Street Courts';
    event(picker.field, 'input');
    assert.deepEqual(picker.list.items.map(item => item.textContent), [eighth]);
    event(picker.list.items[0], 'click');
    assert.equal(picker.field.value, eighth);
    assert.equal(review('8th Street Courts, Hermosa Beach, CA').current, eighth);
    assert.equal(review('8th Street Courts, Manhattan Beach, CA').current,
        '8th Street Courts, Manhattan Beach, California, USA');
    const hermosa = review('Hermosa Beach, CA', [oldEighth, eighth]);
    assert.equal(hermosa.choices[0], eighth);
    assert.equal(hermosa.choices.filter(label => label.startsWith('8th Street')).length, 1);
    assert.equal(review(town).cityOnly, true);
    assert.equal(review(uvs).cityOnly, false);
    assert.deepEqual([...review('').choices], []);
    assert.deepEqual([...review('', [town]).choices], [park, uvs]);
    assert.deepEqual([...review('Gainesville').choices], [park, uvs]);
    assert.deepEqual([...review('', ['Gainesville']).choices], [park, uvs]);
    assert.deepEqual([...review('Gainesville, FL').choices], [park, uvs]);
    assert.equal(review('Gainesville, fl, US').current, town);
    assert.equal(review('TK').cityOnly, false);
    assert.equal(review('Dunedin, FL').current, 'Dunedin, Florida, USA');
    assert.deepEqual([...review('Gainesville, GA').choices], []);
    assert.deepEqual([...review(town, [uvs, uvs, town]).choices], [uvs, park]);
    assert.deepEqual([...review(park, [town]).choices], [uvs]);
    assert.deepEqual([...review('Tampa, Florida, USA', [park]).choices], []);
    const reviewOptions = element({items: [], replaceChildren() { this.items = []; },
        appendChild(item) { this.items.push(item); }});
    const edit = element(), cancel = element();
    const dialog = element({open: false, showModal() { this.open = true; }, close() { this.open = false; },
        querySelector(name) { return ({'.venue-review-options': reviewOptions, '.venue-review-edit': edit,
            '.venue-review-cancel': cancel})[name] || element(); }});
    ctx.document.createElement = () => element();
    const submit = () => field.form.dispatchEvent(new Event('submit', {cancelable: true}));
    const field = element({value: town, form: element({dataset: {}, requestSubmit: submit})});
    let saves = 0;
    ctx.installVenueReview(dialog, field, venues, () => {});
    field.form.addEventListener('submit', () => saves++);
    assert.equal(submit(), false);
    assert.equal(dialog.open, true);
    assert.equal(saves, 0);
    event(cancel, 'click');
    assert.equal(saves, 0);
    submit();
    event(reviewOptions.items.find(item => item.textContent.endsWith(uvs)), 'click');
    assert.equal(field.value, uvs);
    assert.equal(saves, 1);
    submit();
    assert.equal(saves, 2);
    field.value = '';
    event(field, 'change');
    assert.equal(submit(), false);
    event(reviewOptions.items.at(-1), 'click');
    assert.equal(field.value, '');
    assert.equal(saves, 3);
    const disabled = form({automatic: false});
    assert.equal(disabled.requests.length, 0);
    disabled.toggle.checked = true;
    event(disabled.toggle, 'change');
    assert.deepEqual(disabled.preferences, [['stats.location.auto.test', 'yes']]);
    const {options} = disabled.requests[0];
    assert.equal(options.enableHighAccuracy, true);
    assert.equal(options.maximumAge, 0);
    await disabled.requests[0].ok({coords: courts});
    assert.equal(disabled.field.value, park);
    assert.equal(disabled.map.length, 0);
    disabled.toggle.checked = false;
    event(disabled.toggle, 'change');
    assert.equal(disabled.field.value, '');

    const rockaway = form();
    await rockaway.requests[0].ok({coords: {latitude: 27.98346, longitude: -82.82822, accuracy: 9}});
    const frenchys = "Frenchy's Rockaway Grill, Clearwater, Florida, USA";
    assert.equal(rockaway.field.value, frenchys);
    assert.equal(rockaway.map.length, 0);
    for (const [latitude, longitude, label] of [
        [27.72020, -82.74110, 'Chris’ Beachside Bar, St. Pete Beach, Florida, USA'],
        [27.96522, -82.77330, 'Crest Lake Park, Clearwater, Florida, USA'],
        [27.96501, -82.77373, 'Crest Lake Park, Clearwater, Florida, USA'],
        [33.84122, -118.33932, 'South Bay Table Tennis, Torrance, California, USA'],
        [29.63794, -82.36998, uvs],
        [33.85380, -118.39881, 'TK, Hermosa Beach, California, USA'],
        [33.85414, -118.39912, 'TK, Hermosa Beach, California, USA'],
        [33.85910, -118.40110, eighth],
        [33.86202, -118.39504, 'Kelly Courts, Hermosa Beach, California, USA'],
        [33.86210, -118.40209, 'Hermosa Beach Pier, Hermosa Beach, California, USA'],
        [33.88350, -118.41200, 'Manhattan Beach Pier, Manhattan Beach, California, USA'],
        [35.29836, -120.65835, 'Swanson Beach Volleyball Complex, San Luis Obispo, California, USA'],
        [33.89162, -118.41645, 'Marine Ave, Manhattan Beach, California, USA'],
        [33.89302, -118.41695, 'Marine Ave, Manhattan Beach, California, USA']
    ]) {
        const beachCourt = form();
        await beachCourt.requests[0].ok({coords: {latitude, longitude, accuracy: 12}});
        assert.equal(beachCourt.field.value, label);
        assert.equal(beachCourt.map.length, 0);
    }
    const beach = {properties: {city: 'Clearwater Beach', country: 'United States', state: 'Florida'}};
    assert.equal(rockaway.ctx.gameLocationLabel([beach], courts, venues), frenchys);
    const existing = form({edit: true, value: 'Previous place'});
    assert.equal(existing.requests.length, 0);
    event(existing.button, 'click');
    existing.requests[0].fail({code: 1});
    assert.equal(existing.field.value, 'Previous place');
    assert.match(existing.status.textContent, /access is off/);

    for (const action of ['type', 'clear', 'cancel', 'submit']) {
        const current = form();
        assert.equal(current.requests.length, 1);
        if (action === 'type') {
            current.field.value = 'Manual place';
            event(current.field, 'input');
        } else if (action === 'clear') event(current.clear, 'click');
        else if (action === 'cancel') event(current.button, 'click');
        else event(current.field.form, 'submit');
        await current.requests[0].ok({coords: courts});
        assert.equal(current.field.value, action === 'type' ? 'Manual place' : '');
    }
    const coarse = form();
    await coarse.requests[0].ok({coords: {...courts, accuracy: 800}});
    assert.equal(coarse.map.length, 0);
    assert.equal(coarse.field.value, '');

    const elsewhere = form();
    for (const v of venues.filter(v => v.bounds)) {
        const [s,w,n,e] = v.bounds;
        const coords = {latitude: (s+n)/2, longitude: (w+e)/2, accuracy: 12};
        assert.equal(elsewhere.ctx.nearbyGameVenue(venues,coords).place, v.place);
        assert.equal(elsewhere.ctx.nearbyGameVenue(venues,{...coords,latitude:n+0.0003}).place, v.place);
        assert.equal(elsewhere.ctx.nearbyGameVenue([v],{...coords,latitude:n+0.001}), undefined);
    }
    const farther = {bounds:[29.6505,-82.34,29.651,-82.33]};
    const closer = {bounds:[29.649,-82.34,29.6498,-82.33]};
    assert.equal(elsewhere.ctx.nearbyGameVenue([farther, closer], sample), closer);
    const oasis = venues.find(v => v.place === 'The Oasis');
    const [s,w,n,e] = oasis.neighborhood;
    const inArea = {latitude: (s+n)/2, longitude: (w+e)/2, accuracy: 10};
    for (const accuracy of [10, 100]) {
        const neighborhood = form();
        await neighborhood.requests[0].ok({coords: {...inArea, accuracy}});
        assert.equal(neighborhood.field.value, 'The Oasis, Dunedin, Florida, USA');
        assert.match(neighborhood.status.textContent, /general area/);
        assert.equal(neighborhood.map.length, 0);
        neighborhood.field.value = 'Another place';
        event(neighborhood.field, 'input');
        assert.equal(neighborhood.status.textContent, '');
        assert.equal(neighborhood.field.value, 'Another place');
    }
    const nearby = elsewhere.ctx.nearbyGameVenue;
    assert.equal(nearby(venues,{latitude:35.29724, longitude:-120.65957, accuracy:8}),undefined);
    assert.equal(nearby(venues,{latitude:35.29836, longitude:-120.65835, accuracy:51}),undefined);
    const mapped = {place:'Example beach',town:'Uvita',state:'',country:'Costa Rica',aliases:[],bounds:[9.15,-83.74,9.15,-83.74]};
    const found = await elsewhere.ctx.lookupGameLocation({latitude:9.15, longitude:-83.74, accuracy:7}, [mapped], new AbortController().signal);
    assert.equal(found.label, 'Example beach, Uvita, Costa Rica');
    const wecksteins = venues.find(v => v.place === 'Wecksteins’ House');
    const [south, west, north, east] = wecksteins.neighborhood;
    const areaCenter = {latitude: (south+north)/2, longitude: (west+east)/2, accuracy: 100};
    const redondo = form();
    await redondo.requests[0].ok({coords: areaCenter});
    assert.equal(redondo.field.value, 'Wecksteins’ House, Redondo Beach, California, USA');
    assert.match(redondo.status.textContent, /general area/);
    assert.equal(redondo.map.length, 0);
    assert.equal(nearby(venues, {...areaCenter, longitude:east}), undefined);
    assert.equal(nearby(venues, {...areaCenter, accuracy:151}), undefined);
    assert.equal(nearby([oasis], {latitude:s, longitude:w, accuracy:10}), oasis);
    assert.equal(nearby([oasis], {...inArea, latitude:n}), undefined);
    assert.equal(nearby([oasis], {...inArea, longitude:e}), undefined);
    assert.equal(nearby([oasis], {...inArea, accuracy:151}), undefined);
    assert.equal(nearby([{neighborhood:[29.64,-82.35,29.66,-82.33]}, closer], sample), closer);
    const outside = form();
    await outside.requests[0].ok({coords: {...inArea, latitude:n+0.001}});
    assert.equal(outside.map.length, 1);
    assert.equal(outside.map[0].url.hostname, 'photon.komoot.io');
    assert.equal(outside.field.value, 'Tampa, Florida, USA');
    const home = form({match:'Dan’s House'});
    await home.requests[0].ok({coords: sample});
    assert.equal(home.field.value,'Dan’s House, Gainesville, Florida, USA');
    assert.equal(home.map.length,1);
    assert.equal(home.map[0].url,'/api/game-location/nearby');
    assert.equal(home.map[0].opts.method,'POST');
    assert.deepEqual(JSON.parse(home.map[0].opts.body),{cell:'ad8aa1bf40807272de94d3d5e9ddd08ebb7d51f8e32a8bc88436dacca3467b1e'});
    for (const match of [null, 'The Oasis', 'Unlisted']) {
        const miss = form({match});
        await miss.requests[0].ok({coords: sample});
        assert.equal(miss.map.length,2);
        assert.equal(miss.field.value,'Tampa, Florida, USA');
    }
    const imprecise = form({match:'Dan’s House'});
    await imprecise.requests[0].ok({coords:{...sample, accuracy:90}});
    assert.equal(imprecise.map.length,1);
    assert.equal(imprecise.field.value,'Tampa, Florida, USA');
    let resolve;
    const during = form({match:new Promise(r => { resolve=r; })});
    const lookup = during.requests[0].ok({coords:sample});
    while (!during.map.length) await new Promise(r => setImmediate(r));
    during.field.value='My place';
    event(during.field,'input');
    resolve('Dan’s House');
    await lookup;
    assert.equal(during.field.value,'My place');
    assert.equal(during.map.length,1);
    await elsewhere.requests[0].ok({coords: {latitude: 27.950623, longitude: -82.457245, accuracy: 9}});
    assert.equal(elsewhere.field.value, 'Tampa, Florida, USA');
    assert.equal(elsewhere.map[0].url.searchParams.get('lat'), '27.9506');
    assert.equal(elsewhere.map[0].opts.credentials, 'omit');
    assert.equal(elsewhere.map[0].opts.referrerPolicy, 'no-referrer');
    const site = {properties: {name: 'Abby Wambach Park', osm_key: 'leisure', osm_value: 'pitch',
        city: 'Gainesville', state: 'Florida', country: 'United States'}, geometry: {coordinates: [courts.longitude, courts.latitude]}};
    assert.equal(elsewhere.ctx.gameLocationLabel([site], courts, venues), park);
    assert.equal(elsewhere.ctx.gameLocationLabel([site], {...courts, latitude: 29.7}, venues), 'Gainesville, Florida, USA');
    console.log('Location permission, manual override, public court and fallback checks passed.');
})();
