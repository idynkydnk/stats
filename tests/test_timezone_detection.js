const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

async function check({savedZone = '', renderedDay = '2026-12-08', ok = true, previous = null, fail = false} = {}) {
    let ready, requests = 0, reloads = 0;
    const stored = new Map(previous ? [['stats-timezone-reload', previous]] : []);
    class LocalDate {
        getFullYear() { return 2026; }
        getMonth() { return 11; }
        getDate() { return 7; }
    }
    const context = vm.createContext({
        Date: LocalDate,
        Intl: {DateTimeFormat: () => ({resolvedOptions: () => ({timeZone: 'America/New_York'})})},
        document: {
            getElementById: () => null,
            querySelectorAll: () => [],
            addEventListener: (event, callback) => { ready = callback; },
            querySelector: selector => selector.includes('stats-timezone')
                ? {content: savedZone} : (renderedDay ? {content: renderedDay} : null),
        },
        sessionStorage: {getItem: key => stored.get(key), setItem: (key, value) => stored.set(key, value)},
        window: {location: {reload: () => { reloads++; }}},
        fetch: async (url, options) => {
            requests++;
            assert.equal(url, '/api/set_timezone');
            assert.deepEqual(JSON.parse(options.body), {timezone: 'America/New_York'});
            if (fail) throw new Error('Offline');
            return {ok};
        },
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/js/menu.js'), 'utf8'), context);
    ready();
    await new Promise(resolve => setImmediate(resolve));
    return {requests, reloads};
}

(async () => {
    assert.deepEqual(await check(), {requests: 1, reloads: 1});
    assert.deepEqual(await check({savedZone: 'America/New_York', renderedDay: '2026-12-07'}), {requests: 0, reloads: 0});
    assert.deepEqual(await check({renderedDay: '2026-12-07'}), {requests: 1, reloads: 0});
    assert.deepEqual(await check({renderedDay: null}), {requests: 1, reloads: 0});
    assert.deepEqual(await check({ok: false}), {requests: 1, reloads: 0});
    assert.deepEqual(await check({fail: true}), {requests: 1, reloads: 0});
    assert.deepEqual(await check({previous: 'America/New_York:2026-12-07'}), {requests: 1, reloads: 0});
    console.log('Timezone detection refreshes wrong-day stats once and preserves forms.');
})().catch(error => { console.error(error); process.exitCode = 1; });
