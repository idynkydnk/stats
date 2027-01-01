// Run with linkedom on NODE_PATH, like test_season_controls.js.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const vm = require('node:vm');
const {parseHTML} = require('linkedom');

const markup = execFileSync('venv/bin/python', ['-c', [
    'from flask import Flask, render_template, session',
    'app = Flask(__name__)',
    'app.secret_key = "test"',
    'with app.test_request_context("/"):',
    '    session["logged_in"] = True',
    '    print(render_template("partials/player_photo_modal.html"))',
    '    print(render_template("partials/pet_characters.html", pet_prompt="scene"))',
].join('\n')], {encoding: 'utf8'});
const {document, Event} = parseHTML('<html><body><textarea id="scene">On the beach</textarea>' + markup + '</body></html>');
const modal = document.getElementById('player-photo-modal');
const profile = modal.querySelector('.pet-characters');
const library = document.querySelector('[data-prompt="scene"]');
const source = fs.readFileSync('templates/partials/player_photo_modal.html', 'utf8');
const show = source.slice(source.indexOf('function showPlayerPets('), source.indexOf('function updateListAvatarPreview('));
const script = fs.readFileSync('static/js/pet-characters.js', 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
const pets = [{id: 'a', name: 'Milo', ready: true, status: 'completed', job_id: 1, player_name: null}];
const requests = [];
let release;
const fetch = async (url, options) => {
    requests.push(url);
    if (requests.length === 1) {
        await new Promise(resolve => release = resolve);
        return {ok: true, json: async () => ({pets: []})};
    }
    if (options.method === 'PUT') {
        assert.equal(url, '/api/pets/a/player');
        assert.equal(options.headers['Content-Type'], 'application/json');
        pets[0].player_name = JSON.parse(options.body).player_name;
    } else if (options.method === 'POST') {
        assert.equal(url, '/api/pets');
        assert.equal(options.body.get('player_name'), 'Jo');
        assert.equal(options.body.get('name'), 'Rex');
        assert.ok(options.body.get('photo'));
        pets.push({...pets[0], id: 'b', name: 'Rex', player_name: 'Jo'});
    }
    return {ok: true, json: async () => ({pets})};
};

async function run() {
    const ctx = {document, Event, modal, fetch, FormData, clearTimeout, setTimeout, confirm: () => true};
    vm.runInNewContext(show + '\n' + script, ctx);
    assert.equal(requests.length, 0, 'A closed profile should not load private pets');
    ctx.showPlayerPets('Alex');
    profile.querySelector('input[type=text]').value = 'Draft';
    ctx.showPlayerPets('');
    ctx.showPlayerPets('Jo');
    await tick();
    release();
    await tick();
    assert.equal(profile.querySelector('input[type=text]').value, '');
    const saved = profile.querySelector('[data-saved-pets] button');
    assert.equal(saved.textContent, 'Add Milo');
    await saved.onclick();
    assert.equal(pets[0].player_name, 'Jo');
    assert.equal(profile.querySelector('article strong').textContent, 'Milo');
    assert.equal(profile.querySelector('article button').textContent, 'Remove from profile');
    await profile.querySelector('article button').onclick();
    assert.equal(pets[0].player_name, null);
    assert.equal(profile.querySelector('article'), null);
    profile.querySelector('input[type=text]').value = 'Rex';
    profile.querySelector('input[type=file]').files = [new Blob(['photo'])];
    await profile.querySelector('[data-create]').onclick();
    assert.equal(profile.querySelector('article strong').textContent, 'Rex');
    const scene = document.getElementById('scene');
    scene.setSelectionRange = () => {};
    library.open = true;
    library.dispatchEvent(new Event('toggle'));
    await tick();
    library.querySelector('article button').onclick();
    assert.equal(scene.value, 'On the beach\nInclude Milo in the picture.');
    console.log('Profile switching, saved and new pets, unlinking and manual picture prompts passed.');
}
run().catch(error => { console.error(error); process.exitCode = 1; });
