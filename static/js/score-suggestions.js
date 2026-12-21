// Keep common scores for empty fields; search every two-digit score when typing.
function winnerScoreSuggestions(query, defaults) {
    const prefix = (query || '').trim();
    if (!prefix) return defaults;
    const scores = new Set(Array.from({ length: 100 }, (_, score) => String(score)));
    defaults.forEach(score => scores.add(String(score)));
    return Array.from(scores)
        .filter(score => score.startsWith(prefix))
        .sort((a, b) => Number(a) - Number(b));
}

function isPingPongGame() {
    const name = document.getElementById('game_name')?.value || '';
    return name.toLowerCase().replace(/[\s-]/g, '') === 'pingpong'
        && document.getElementById('is_tie')?.value !== '1';
}

function pingPongWinnerScores(scores) {
    return [11, ...scores.filter(score => Number(score) !== 11)];
}

// Both common scores and player-specific scores can be used for ping pong.
function losingScoresFromWinner(value) {
    if (!value || !/^\d+$/.test(value)) return null;
    const winner = Number(value);
    if (winner > 999) return null;
    const start = Math.max(0, winner - 2);
    return Array.from({length: start + 1}, (_, index) => start - index);
}
