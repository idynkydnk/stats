// Keep only card numbers in memory. Picking a stat never sends it anywhere.
(() => {
    const root = document.querySelector('.yr');
    const tools = root.querySelector('.yr-tools');
    const search = root.querySelector('#yr-search');
    const section = root.querySelector('#yr-section');
    const picks = root.querySelector('#yr-picks');
    const count = root.querySelector('#yr-count');
    const feedback = root.querySelector('.yr-feedback');
    const status = root.querySelector('#yr-status');
    const copy = root.querySelector('#yr-copy');
    const normalize = value => value.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[–—]/g, '-');
    const standings = root.querySelector('.yr-standings');
    if (standings) {
        const field = standings.querySelector('.yr-player-search');
        const input = field.querySelector('input');
        const empty = standings.querySelector('.yr-player-empty');
        const players = Array.from(standings.querySelectorAll('tbody tr'), row => ({
            row, name: normalize(row.querySelector('th').textContent)
        }));
        input.addEventListener('input', () => {
            const query = normalize(input.value.trim());
            for (const {row, name} of players) row.hidden = !name.includes(query);
            empty.hidden = players.some(({row}) => !row.hidden);
            standings.querySelector('table').hidden = !empty.hidden;
        });
        field.hidden = false;
    }
    const chapters = Array.from(root.querySelectorAll('.yr-chapter'), chapter => ({
        chapter,
        cards: Array.from(chapter.querySelectorAll('.yr-stat'), card => ({
            card,
            star: card.querySelector('.yr-star'),
            number: card.querySelector('.yr-number').textContent,
            text: normalize(card.textContent)
        }))
    }));
    const chosen = new Set();
    let onlyPicks = false;

    function update() {
        const query = normalize(search.value.trim());
        let shown = 0;
        for (const {chapter, cards} of chapters) {
            const inSection = !section.value || section.value === chapter.dataset.section;
            let matches = 0;
            for (const {card, number, text} of cards) {
                card.hidden = !inSection || (onlyPicks && !chosen.has(number)) || !text.includes(query);
                if (!card.hidden) matches++;
            }
            chapter.hidden = !matches;
            shown += matches;
        }
        count.textContent = chosen.size;
        picks.setAttribute('aria-pressed', String(onlyPicks));
        const list = Array.from(chosen).sort().join(', ');
        status.textContent = !shown ? (onlyPicks && !chosen.size
            ? 'No picks yet. Tap Picks again, then star a stat.'
            : 'No matches. Try a different search or section.')
            : onlyPicks ? 'Your picks · ' + list
            : query || section.value ? shown + (shown === 1 ? ' stat' : ' stats') : '';
        feedback.hidden = !status.textContent;
        copy.hidden = !onlyPicks || !list || !navigator.clipboard;
        copy.textContent = 'Copy numbers';
    }

    function filter() {
        const pinned = tools.getBoundingClientRect().top <= 1;
        update();
        if (pinned) root.querySelector('.yr-intro').scrollIntoView({block: 'start'});
    }

    for (const {cards} of chapters) {
        for (const {star, number} of cards) {
            star.hidden = false;
            star.addEventListener('click', () => {
                if (!chosen.delete(number)) chosen.add(number);
                star.setAttribute('aria-pressed', String(chosen.has(number)));
                update();
            });
        }
    }
    search.addEventListener('input', filter);
    section.addEventListener('change', filter);
    copy.addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(Array.from(chosen).sort().join(', '));
            copy.textContent = 'Copied!';
        } catch {
            copy.textContent = 'Select the numbers to copy';
        }
    });
    picks.addEventListener('click', () => {
        onlyPicks = !onlyPicks;
        section.value = '';
        search.value = '';
        filter();
    });
    root.querySelector('.yr-return').addEventListener('click', event => {
        event.preventDefault();
        root.scrollIntoView({block: 'start'});
    });
    tools.hidden = false;
    update();
})();
