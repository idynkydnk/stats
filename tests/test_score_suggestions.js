const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const helper = fs.readFileSync('static/js/score-suggestions.js', 'utf8');
const expected = ['2', ...Array.from({length: 10}, (_, i) => String(20 + i))];

for (const template of ['add_game.html', 'add_vollis_game.html']) {
    const html = fs.readFileSync(`templates/${template}`, 'utf8');
    const field = {id: 'winner_score', value: '', handlers: {}, addEventListener(event, fn) { this.handlers[event] = fn; }};
    const list = {style: {}, addEventListener() {}};
    let shown;
    const context = {
        document: {getElementById: id => id === 'winner_score' ? field : list},
        showList: (_, __, items) => { shown = Array.from(items); },
        filterList: (_, __, items, predicate) => { shown = Array.from(items.filter(predicate)); },
    };
    vm.createContext(context);
    vm.runInContext(helper, context);
    const start = html.indexOf('function setupAutocomplete(');
    vm.runInContext(html.slice(start, html.indexOf('\n}', start) + 2), context);
    context.setupAutocomplete('winner_score', field => context.winnerScoreSuggestions(field.value, ['21', '15']));
    field.handlers.focus();
    assert.deepEqual(shown, ['21', '15']);
    field.value = '2'; field.handlers.input();
    assert.deepEqual(shown, expected, `${template}: typing 2 must show all prefix matches`);
    field.value = '20'; field.handlers.input();
    assert.deepEqual(shown, ['20']);
    field.value = ''; field.handlers.input();
    assert.deepEqual(shown, ['21', '15']);
}

const html = fs.readFileSync('templates/add_other_game.html', 'utf8');
let pending, shown;
const context = {
    document: {activeElement: null, getElementById: id => id === 'score_type' ? {value: 'individual'} : {style: {}, innerHTML: 'scores'}},
    fetchCommonScoresThen: callback => { pending = callback; },
    showScoreList: (_, scores) => { shown = Array.from(scores); },
};
vm.createContext(context);
vm.runInContext(helper, context);
vm.runInContext(html.slice(html.indexOf('let _currentScoreInput = null;'), html.indexOf('function getSelectedPlayers(')), context);
for (const id of ['winner_score', 'winner1_score', 'winner15_score']) {
    const field = {id, name: id, value: '2', getBoundingClientRect: () => ({bottom: 0, left: 0, width: 100})};
    context.document.activeElement = field;
    context.openCommonScoreDropdown(field);
    assert.deepEqual(shown, expected, `Other games ${id}: prefix choices must appear immediately`);
    field.value = ''; context.openCommonScoreDropdown(field);
    field.value = '2'; context.openCommonScoreDropdown(field);
    pending({winner_individual_scores: [21, 15]});
    assert.deepEqual(shown, expected, 'Late common-score results must respect the current typed prefix');
    context.document.activeElement = null;
    shown = [];
    pending({winner_individual_scores: [21, 15]});
    assert.deepEqual(shown, [], 'Late results must not reopen a blurred dropdown');
}
console.log('Winner score typing, clearing, dynamic fields, and delayed responses passed.');

// Ping pong normally has individual scores, but some accounts use team scores.
const fields = {};
for (const id of ['game_name', 'score_type', 'winner1_score', 'loser1_score', 'winner_score',
                  'loser_score', 'is_tie', 'game_type', 'winner2-entry', 'loser2-entry', 'comment']) {
    fields[id] = {id, name: id, value: '', style: {display: 'none'}};
}
Object.assign(context, {winnerCount: 1, loserCount: 1, isOneOnOne: false});
context.document.getElementById = id => fields[id];
vm.runInContext(html.slice(html.indexOf('function playerEntryRowVisible('), html.indexOf('function ensurePlayerRowCountFromLastGame(')), context);
vm.runInContext(html.slice(html.indexOf('function getNextFocusAfterPlayer('), html.indexOf("setupPlayerAutocomplete(document.getElementById('winner1')")), context);
fields.game_name.value = '  PING pong ';
for (const type of ['individual', 'team']) {
    fields.score_type.value = type;
    const winner = fields[type === 'individual' ? 'winner1_score' : 'winner_score'];
    const loser = fields[type === 'individual' ? 'loser1_score' : 'loser_score'];
    assert.equal(context.getNextFocusAfterPlayer('winner1'), 'loser1');
    assert.equal(context.getNextFocusAfterPlayer('loser1'), winner.id);
    assert.equal(context.getNextFieldAfterScore(winner), loser);
    context.document.activeElement = winner;
    context.openCommonScoreDropdown(winner);
    assert.deepEqual(shown, [11], '11 is available before game history loads');
    const history = pending;
    winner.value = '11';
    context.document.activeElement = loser;
    context.openCommonScoreDropdown(loser);
    history({winner_individual_scores: [15], loser_individual_scores: [5, 10], loser_scores: [10, 9]});
    assert.deepEqual(shown, [9,8,7,6,5,4,3,2,1,0]);
    winner.value = '15';
    context.openCommonScoreDropdown(loser);
    assert.equal(shown[0], 13);
    assert.equal(shown.at(-1), 0);
    winner.value = '';
    context.openCommonScoreDropdown(loser);
    assert.deepEqual(shown, []);
}
fields.score_type.value = 'individual';
fields.is_tie.value = '1';
assert.equal(context.getNextFocusAfterPlayer('winner1'), 'winner1_score');
fields.is_tie.value = '0';
context.winnerCount = 2;
assert.equal(context.getNextFocusAfterPlayer('winner1'), 'winner1_score');
context.winnerCount = 1;
fields.game_name.value = 'Sequence';
assert.equal(context.getNextFocusAfterPlayer('winner1'), 'winner1_score');
console.log('Ping pong player order, countdown, and individual game defaults passed.');

const edit = fs.readFileSync('templates/edit_other_game.html', 'utf8');
const editContext = vm.createContext({
    ...context, winnerCount: 1, loserCount: 1,
    fetchCommonScoresThen() { assert.fail('Loser options should use the current winner score'); }
});
vm.runInContext(helper, editContext);
vm.runInContext(edit.slice(edit.indexOf('let _currentScoreInput'), edit.indexOf('function getSelectedPlayers(')), editContext);
fields.game_name.value = 'Ping pong';
fields.common_score_dropdown = {style: {}};
for (const type of ['individual', 'team']) {
    fields.score_type.value = type;
    fields[type === 'individual' ? 'winner1_score' : 'winner_score'].value = '12';
    const loser = fields[type === 'individual' ? 'loser1_score' : 'loser_score'];
    loser.getBoundingClientRect = () => ({bottom: 10, left: 10, width: 80});
    editContext.document.activeElement = loser;
    editContext.openCommonScoreDropdown(loser);
    assert.deepEqual(shown, [10,9,8,7,6,5,4,3,2,1,0]);
}
console.log('Ping pong score corrections use the same countdown.');
