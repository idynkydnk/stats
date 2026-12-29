// Reuse the doubles form's autocomplete, narrowing each step to unplayed pairs.
function tournamentPlayers(games, pool, names, index) {
    const choices = new Set();
    for (const game of games) {
        if (pool && game.title !== 'Pool ' + pool) continue;
        for (const [winners, losers] of [[game.left, game.right], [game.right, game.left]]) {
            const valid = names.slice(0, index).every((name, i) =>
                !name || (i < 2 ? winners : losers).some(player => player.toLowerCase() === name.toLowerCase()));
            if (!valid) continue;
            for (const player of index < 2 ? winners : losers) choices.add(player);
        }
    }
    return [...choices];
}

function setupTournamentEntry(games, nameFields) {
    const form = document.getElementById('add-game-form');
    const pools = [...form.querySelectorAll('[name=pool]')];
    const fields = nameFields.map(id => document.getElementById(id));
    const popup = document.getElementById('saved-game-popup');
    const another = document.getElementById('saved-game-add-another');
    const selected = () => pools.find(input => input.checked)?.value || '';
    let returnTo = '';
    function updatePools() {
        for (const radio of pools) {
            if (!radio.value) continue;
            radio.disabled = !games.some(game => game.title === 'Pool ' + radio.value);
            if (radio.disabled && radio.checked) pools[0].checked = true;
        }
    }
    updatePools();
    pools.forEach(radio => radio.addEventListener('change', () => {
        const available = tournamentPlayers(games, selected(), [], 0);
        if (fields.some(input => input.value.trim() && !available.includes(input.value.trim()))) {
            fields.forEach(input => {
                input.value = '';
                updateClearVisibility(input.closest('.autocomplete'));
            });
        }
        const first = fields.find(input => !input.value.trim());
        if (first) first.focus();
    }));
    another.addEventListener('click', () => { returnTo = ''; });
    popup.addEventListener('close', () => {
        if (returnTo) window.location.replace(returnTo);
    });
    return {
        players(field) {
            return tournamentPlayers(games, selected(), fields.map(f => f.value.trim()), fields.indexOf(field));
        },
        saved(result) {
            games = result.remaining;
            form.elements.version.value = result.version;
            document.getElementById('entry-progress').textContent = result.stage + ' · ' + result.played + '/10';
            updatePools();
            returnTo = result.back;
            window.showSavedGamePopup(result.saved_game);
            if (!games.length) {
                another.hidden = true;
                const done = document.getElementById('saved-game-close');
                done.textContent = result.played === 10 ? 'View results' : 'Draft partners';
                done.focus();
            }
        }
    };
}
