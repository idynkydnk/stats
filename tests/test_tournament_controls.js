// Run with linkedom on NODE_PATH, like test_season_controls.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {parseHTML} = require('linkedom');
const script = fs.readFileSync(path.join(__dirname, '../static/js/tournaments.js'), 'utf8');

function game(key, pairing) {
    return `<article id="match-${key}" data-pairing="${pairing}">
        <form data-change><input type="hidden" name="key" value="${key}">
        <input name="a"><button name="action" value="score">Save</button></form></article>`;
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
