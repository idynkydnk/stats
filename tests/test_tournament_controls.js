// Run with linkedom on NODE_PATH, like test_season_controls.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {parseHTML} = require('linkedom');
const script = fs.readFileSync(path.join(__dirname, '../static/js/tournaments.js'), 'utf8');
const roster = fs.readFileSync(path.join(__dirname, '../static/js/player-suggestions.js'), 'utf8');

{
    const player = '<div class="tour-player"><label><span></span><input name="players"></label>' +
        '<div class="tour-suggestions" hidden></div></div>';
    const {document, Event} = parseHTML(`<html><body>
        <form id="tour-new"><div id="tour-mode"></div><p id="tour-pot"></p>
        <button data-clear-lineup></button><button type="submit"></button>
        ${player.repeat(3)}
        <datalist id="tour-roster"><option value="Abby"><option value="Bob"><option value="Ben"></datalist>
        </form></body></html>`);
    document.querySelector('form').elements = {timezone: {}, balanced: document.createElement('input'),
        buy_in: document.createElement('input')};
    const fields = [...document.querySelectorAll('[name=players]')];
    fields.forEach(input => { input.select = () => {}; });
    fields[2].value = 'Ben';
    vm.runInNewContext(roster + '\n' + script, {document, window: {addEventListener() {}}});
    fields[0].focus();
    fields[0].value = 'b';
    fields[0].dispatchEvent(new Event('input'));
    const choices = () => [...document.querySelectorAll('.tour-suggestions:not([hidden]) button')];
    assert.deepEqual(choices().map(b => b.textContent), ['Bob', 'Abby']);
    choices()[0].click();
    assert.equal(fields[0].value, 'Bob');
    assert.deepEqual(choices().map(b => b.textContent), ['Abby'], 'advance and exclude selected players');
}

function game(key, pairing) {
    return `<article id="match-${key}" data-pairing="${pairing}">
        <form data-change><input type="hidden" name="key" value="${key}">
        <input name="a"><button name="action" value="score">Save</button></form></article>`;
}

{
    const {document, Event} = parseHTML(`<html><body>
        <form id="add-game-form">
            <input name="pool" value=""><input name="pool" value="A"><input name="pool" value="B">
            <input id="winner1"><input id="winner2"><input id="loser1"><input id="loser2">
            <p id="entry-progress"></p>
        </form>
        <dialog id="saved-game-popup"><button id="saved-game-add-another"></button>
            <button id="saved-game-close"></button></dialog>
    </body></html>`);
    const byId = id => document.getElementById(id);
    const form = byId('add-game-form');
    form.elements = {version: {value: '1'}};
    const redirects = [];
    const context = {document, window: {location: {replace: path => redirects.push(path)}, showSavedGamePopup() {}}};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/tournament-entry.js'), 'utf8'), context);
    const games = [
        {title: 'Pool A', left: ['A', 'B'], right: ['C', 'D']},
        {title: 'Pool A', left: ['A', 'C'], right: ['B', 'D']},
        {title: 'Pool B', left: ['E', 'F'], right: ['G', 'H']},
    ];
    const entry = context.setupTournamentEntry(games, ['winner1', 'winner2', 'loser1', 'loser2']);
    assert.equal(entry.players(byId('winner1')).length, 8);
    const poolA = form.querySelector('[value=A]');
    poolA.checked = true;
    poolA.dispatchEvent(new Event('change'));
    assert.deepEqual([...entry.players(byId('winner1'))], ['A', 'B', 'C', 'D']);
    byId('winner1').value = 'd';
    byId('winner2').value = 'C';
    assert.deepEqual([...entry.players(byId('loser1'))], ['A', 'B']);
    const result = {stage: 'Pool play', played: 4, version: '2', remaining: games.slice(1), back: '/scorecard/'};
    entry.saved(result);
    assert.equal(form.elements.version.value, '2');
    assert(!entry.players(byId('winner2')).includes('C'));
    byId('saved-game-add-another').click();
    byId('saved-game-popup').dispatchEvent(new Event('close'));
    assert.deepEqual(redirects, []);
    entry.saved({...result, played: 6, stage: 'Partner draft', remaining: [], back: '/scorecard/#draft'});
    assert(byId('saved-game-add-another').hidden);
    byId('saved-game-popup').dispatchEvent(new Event('close'));
    assert.deepEqual(redirects, ['/scorecard/#draft']);
}

(async () => {
    const courts = game('one', 'A') + game('two', 'B') + game('three', 'C');
    const {document, Event} = parseHTML(`<html><body><main id="tour-live">${courts}</main></body></html>`);
    let requests = 0;
    const fetch = async (url, {body}) => {
        requests++;
        assert.equal(url, '/tournaments/example/');
        assert.equal(body.get('action'), 'score');
        if (requests === 1) return {ok: false, json: async () => ({error: 'Needs 21'})};
        return {ok: true, text: async () => '<section class="tour-banner">Saved</section>' +
            game('one', 'A') + game('two', 'B') + game('three', 'New partners')};
    };
    class Form extends FormData { constructor() { super(); } }
    vm.runInNewContext(script, {document, fetch, location: {pathname: '/tournaments/example/'},
        FormData: Form, window: {scrollBy() {}}});
    const form = document.querySelector('form');
    const submit = () => {
        const event = new Event('submit', {bubbles: true, cancelable: true});
        event.submitter = form.querySelector('button');
        form.dispatchEvent(event);
    };
    const score = key => document.querySelector('#match-' + key + ' [name=a]');
    score('one').value = '15';
    score('two').value = '18';
    score('three').value = '13';
    submit();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(document.querySelector('[role=alert]').textContent, 'Needs 21');
    assert.equal(score('one').value, '15');
    score('one').value = '21';
    submit();
    submit();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(requests, 2, 'block duplicate taps while saving');
    assert.ok(document.querySelector('.tour-banner'), document.querySelector('[role=alert]')?.textContent);
    assert.equal(score('two').value, '18', 'keep partially entered scores on the other net');
    assert.equal(score('three').value, '', 'never move an unsaved score to new teams');
})().catch(error => { console.error(error); process.exitCode = 1; });

(async () => {
    const url = 'https://stats.example/tournament/live/abc';
    const {document, Event} = parseHTML(`<html><body><main id="tour-live">
        <article id="tour-sharing"><form data-link><button name="action" value="share">Create</button></form></article>
        ${game('one', 'A')}</main></body></html>`);
    let copied, sent;
    const navigator = {clipboard: {writeText: async text => { copied = text; }}, share: async data => { sent = data.url; }};
    const fetch = async (_, {body}) => {
        assert.equal(body.get('action'), 'share');
        return {ok: true, text: async () => `<section class="tour-banner"></section>
            <article id="tour-sharing"><input id="tour-url" value="${url}">
            <button data-send-link hidden>Share</button><button data-copy-link>Copy live link</button></article>`};
    };
    class Form extends FormData { constructor() { super(); } }
    vm.runInNewContext(script, {document, navigator, fetch, location: {pathname: '/tournaments/example/'},
        FormData: Form, window: {scrollBy() {}}, setTimeout() {}});
    document.querySelector('[name=a]').value = '13';
    const event = new Event('submit', {bubbles: true, cancelable: true});
    event.submitter = document.querySelector('button');
    document.querySelector('[data-link]').dispatchEvent(event);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(document.querySelector('[name=a]').value, '13');
    assert.equal(document.querySelector('[data-send-link]').hidden, false);
    document.querySelector('[data-send-link]').click();
    document.querySelector('[data-copy-link]').click();
    assert.equal(sent, url);
    assert.equal(copied, url);
})().catch(error => { console.error(error); process.exitCode = 1; });

(async () => {
    const {document, Event} = parseHTML(`<html><body><p id="tour-status"></p>
        <div id="tour-board"><section class="tour-banner" data-version="1">0 games</section></div>
        <section hidden id="tour-ended"></section></body></html>`);
    let timer, response, calls = [];
    const fetch = async url => { calls.push(url); return response; };
    const location = {pathname: '/tournament/live/abc'};
    const watch = fs.readFileSync(path.join(__dirname, '../static/js/tournament-public.js'), 'utf8');
    vm.runInNewContext(watch, {document, fetch, location, AbortController, window: {addEventListener() {}},
        setTimeout: callback => { timer = callback; return callback; },
        clearTimeout: callback => { if (timer === callback) timer = null; }});
    const board = document.getElementById('tour-board');
    response = {status: 204};
    const original = board.firstChild;
    await timer();
    assert.equal(board.firstChild, original);
    assert.equal(calls[0], location.pathname + '?since=1');
    response = {status: 200, ok: true, text: async () => '<section class="tour-banner" data-version="2">1 game</section>'};
    await timer();
    assert.equal(board.textContent, '1 game');
    response = {status: 503};
    await timer();
    assert.equal(calls.at(-1), location.pathname + '?since=2');
    assert.equal(board.textContent, '1 game');
    assert.match(document.getElementById('tour-status').textContent, /Reconnecting/);
    document.hidden = true;
    document.dispatchEvent(new Event('visibilitychange'));
    assert.equal(timer, null);
    response = {status: 404};
    document.hidden = false;
    document.dispatchEvent(new Event('visibilitychange'));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(board.textContent, '');
    assert.equal(document.getElementById('tour-ended').hidden, false);
    assert.equal(timer, null);
})().catch(error => { console.error(error); process.exitCode = 1; });
