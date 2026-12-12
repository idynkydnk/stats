// Run with linkedom on NODE_PATH, as in test_season_controls.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { parseHTML } = require('linkedom');

const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
const doubles = read('templates/stats.html');
const header = read('templates/partials/standings_header.html');
const buttons = doubles.match(/<button [^>]*class="sr-rating-info-btn"[\s\S]*?<\/button>/g);
const dialogMarkup = doubles.match(/<dialog [\s\S]*?<\/dialog>/)[0];
const { document, Event } = parseHTML(`<html><body>${header}${buttons.join('')}${dialogMarkup}</body></html>`);

let timer;
const requests = [];
const window = { location: new URL('https://stats.test/stats/2026/?view=shared') };
const context = vm.createContext({
    document, window, URL, URLSearchParams, AbortController,
    setTimeout(callback) { timer = callback; },
    clearTimeout() { timer = null; },
    fetch(url, {signal}) {
        return new Promise(resolve => requests.push({ url, signal, resolve }));
    },
});
for (const script of ['stats-sharing', 'stats']) {
    vm.runInContext(read('static/js/' + script + '.js'), context);
}
document.dispatchEvent(new Event('DOMContentLoaded'));

const input = document.getElementById('sr-search');
const clear = document.getElementById('sr-search-clear');
const status = document.getElementById('sr-search-status');
const results = document.getElementById('sr-player-results');
const searching = () => document.body.classList.contains('sr-searching');
function type(value) {
    input.value = value;
    input.dispatchEvent(new Event('input'));
}

async function checkSearch() {
    type('R');
    assert.equal(searching(), false);
    assert.match(status.textContent, /one more/);
    assert.equal(timer, null);

    type('ry');
    const old = timer();
    type('Ryan');
    assert.ok(requests[0].signal.aborted);
    assert.match(status.textContent, /Searching/);
    const current = timer();
    assert.equal(requests[1].url, '/api/search_all_players?q=ryan&view=shared');
    const player = { name: 'Ryan <B>', most_recent_year: 2025, has_doubles: true, has_vollis: true };
    requests[1].resolve({ ok: true, json: () => [player, { name: 'Ryder' }] });
    await current;
    requests[0].resolve({ ok: true, json: () => [] });
    await old;
    assert.equal(results.children.length, 1);
    assert.equal(results.querySelector('strong').textContent, player.name);
    const profile = new URL(results.firstElementChild.getAttribute('href'), window.location);
    assert.equal(profile.pathname + profile.search, '/player/2025/Ryan%20%3CB%3E/?view=shared');
    assert.match(status.textContent, /1 match /);

    type('zz');
    assert.equal(results.children.length, 0);
    const empty = timer();
    requests[2].resolve({ ok: true, json: () => [] });
    await empty;
    assert.match(status.textContent, /No players/);
    clear.click();
    assert.equal(input.value, '');
    assert.equal(searching(), false);
    assert.ok(clear.hidden);

    type('bo');
    const failed = timer();
    requests[3].resolve({ ok: false });
    await failed;
    assert.match(status.textContent, /try again/);
    assert.equal(searching(), false);
    type('bob');
    input.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }));
    assert.equal(timer, null);
    assert.equal(status.textContent, '');
    assert.equal(searching(), false);

    window.location = new URL('https://stats.test/vollis_stats/2026/?format=Four+corners&view=shared');
    const link = context.playerSearchLink(player);
    const url = new URL(link.getAttribute('href'), window.location);
    assert.equal(url.pathname, '/vollis_player/2025/Ryan%20%3CB%3E/');
    assert.equal(url.searchParams.get('format'), 'Four corners');
    assert.equal(url.searchParams.get('view'), 'shared');
}

// Supply native dialog methods that linkedom doesn't implement.
const dialog = document.querySelector('dialog');
dialog.showModal = () => { dialog.open = true; };
dialog.close = () => { dialog.open = false; };
assert.equal(buttons.length, 2);
for (const button of document.querySelectorAll('.sr-rating-info-btn')) {
    for (let i = 0; i < 2; i++) {
        button.click();
        assert.equal(dialog.open, true);
        dialog.querySelector('button').click();
        assert.equal(dialog.open, false);
    }
}
checkSearch().then(() => console.log('Standings search and rating controls passed.'));
