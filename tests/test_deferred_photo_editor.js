const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('templates/partials/player_photo_modal.html', 'utf8');
const init = source.slice(source.indexOf('var pendingPageConfig = null;'), source.indexOf('    function openPlayerFromCard'));
const open = source.slice(source.indexOf('function openModal()'), source.indexOf('    function closeModal()'));
const triggers = [];
const avatar = {};
const context = {
  headerAvatarImg: null, headerAvatarFallback: null, faceFocus: null, modal: { hidden: true },
  playerName: 'Example', showPlayerPets() {},
  document: { getElementById(id) { return id === 'player-avatar-img' ? avatar : { addEventListener(event, fn) { triggers.push(fn); } }; } },
  applyCropWhenReady(img, focus) { assert.equal(img, avatar); assert.equal(focus.z, 2); },
  addTitleEditButton() {}, bindEditTriggers() {}, relayoutHeaderAvatar() {}, relayoutModalPhotos() {},
  requestAnimationFrame(fn) { fn(); },
};
let loads = 0;
context.loadPlayer = cfg => { loads++; assert.equal(cfg.name, 'Example'); context.pendingPageConfig = null; };
vm.createContext(context);
vm.runInContext(open + '\n' + init, context);
context.initPage({ name: 'Example', photoUrl: '/large-original.jpg', faceFocus: { x: 30, y: 60, z: 2 } });
assert.equal(loads, 0, 'Navigation must not start editor downloads');
assert.equal(context.modal.hidden, true);
triggers[0]();
assert.equal(loads, 1, 'Opening must load original details/images');
assert.equal(context.modal.hidden, false);
context.openModal();
assert.equal(loads, 1, 'Reopening must retain edited state');
console.log('Photo editor downloads start only when opened; saved avatar crop still initializes.');

const editCard = source.slice(source.indexOf('function openPlayerFromCard('), source.indexOf('    function initList('));
const updateCard = source.slice(source.indexOf('function clearBorrowedPictures('), source.indexOf('    function syncActiveCardProfile('));
let profile = { name: 'Example', usesKTStatsPicture: true, photoUrl: '/kt.jpg', aiImageUrl: '/kt.png', faceFocus: { x: 30, y: 60, z: 2 } };
let editor;
let borrowed = true;
const card = {
  getAttribute() { return JSON.stringify(profile); },
  setAttribute(key, value) { profile = JSON.parse(value); },
  querySelector(key) { return key === '[data-kt-picture]' ? { remove() { borrowed = false; } } : null; },
};
context.loadPlayer = cfg => { editor = cfg; };
context.cardForPlayer = () => card;
context.refreshCardLookSummary = () => {};
context.document.dispatchEvent = () => {};
context.CustomEvent = function () {};
vm.runInContext(editCard + '\n' + updateCard, context);
context.openPlayerFromCard(card);
assert.equal(editor.photoUrl, null);
assert.equal(editor.aiImageUrl, null);
assert.equal(editor.faceFocus.z, 1);
context.updatePlayerCardProfile('Example', { nickname: 'Tester' });
assert.equal(profile.photoUrl, '/kt.jpg', 'Editing details keeps the roster preview');
context.updatePlayerCardProfile('Example', { photoUrl: '/own.jpg', faceFocus: { x: 40, y: 50, z: 3 } });
assert.equal(borrowed, false);
assert.equal(profile.aiImageUrl, null, 'A personal photo takes precedence over the borrowed character');
context.openPlayerFromCard(card);
assert.equal(editor.photoUrl, '/own.jpg');
assert.equal(editor.faceFocus.z, 3);
console.log('Recap roster pictures stay separate from personal photo edits.');
