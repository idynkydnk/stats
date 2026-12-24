// Run without location permissions, networks or a real user's device.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {venues} = require('../data/game_locations.json');
const script = fs.readFileSync('static/js/edit-game-location.js', 'utf8');
const park = 'Forest Park, Gainesville, Florida, USA';
const courts = {latitude: 29.63618, longitude: -82.39129, accuracy: 9};

function element(fields = {}) {
    return Object.assign(new EventTarget(), {value: '', style: {}, classList: {toggle() {}},
        replaceChildren() {}, appendChild() {}, blur() {}}, fields);
}

function form({edit = false, automatic = true, value = ''} = {}) {
    const field = element({value, maxLength: 160, form: element()});
    const status = element(), clear = element(), toggle = edit ? null : element();
    const button = element({querySelector: () => element()});
    const root = element({dataset: {account: 'test', venues: JSON.stringify(venues)},
        querySelector: name => ({'#location-find': button, '#location-auto': toggle, '.location-status': status})[name] ?? (name === '#location-auto' ? null : element())});
    const wrap = element({dataset: {locations: '[]'}, closest: () => root, querySelector: name =>
        ({input: field, '.clear-field-btn': clear})[name] || element()});
    const requests = [], map = [], preferences = [];
    const ctx = {
        navigator: {geolocation: {getCurrentPosition(ok, fail, options) { requests.push({ok, fail, options}); }}},
        window: element({isSecureContext: true}),
        document: element({querySelector: () => wrap, querySelectorAll: () => [], getElementById: () => null}),
        localStorage: {getItem: () => automatic ? 'yes' : null, setItem: (...args) => preferences.push(args)},
        Event, AbortController, URL, URLSearchParams, clearTimeout, setTimeout,
        fetch: async (url, opts) => {
            map.push({url, opts});
            return {ok: true, json: async () => ({features: [{properties: {
                name: '123 Main St', housenumber: '123', street: 'Main St', city: 'Tampa',
                state: 'Florida', country: 'United States', countrycode: 'US'
            }}]})};
        }
    };
    vm.runInNewContext(script, ctx);
    return {field, status, clear, toggle, button, requests, map, preferences, ctx};
}

(async function run() {
    const event = (target, type) => target.dispatchEvent(new Event(type));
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
