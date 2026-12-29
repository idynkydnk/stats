(() => {
    const setup = document.getElementById('tour-new');
    if (setup) {
        const fields = setup.elements;
        fields.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || fields.timezone.value;
        const players = [...setup.querySelectorAll('[name=players]')];
        const roster = [...setup.querySelectorAll('#tour-roster option')].map(option => option.value);
        document.addEventListener('pointerdown', event => {
            setup.querySelectorAll('.tour-suggestions:not([hidden])').forEach(list => {
                if (!list.parentElement.contains(event.target)) list.hidden = true;
            });
        });
        players.forEach((input, index) => {
            const row = input.closest('.tour-player');
            const list = row.querySelector('.tour-suggestions');
            input.removeAttribute('list');
            const suggest = query => {
                const taken = new Set(players.map(field => field.value.trim().toLowerCase()));
                const available = roster.filter(name => !taken.has(name.toLowerCase()));
                const matches = rankPlayerSuggestions(available, query).slice(0, 8);
                list.replaceChildren();
                for (const name of matches) {
                    const pick = document.createElement('button');
                    pick.type = 'button';
                    pick.textContent = name;
                    pick.addEventListener('mousedown', event => event.preventDefault());
                    pick.addEventListener('click', () => {
                        input.value = name;
                        list.hidden = true;
                        const next = players.slice(index + 1).find(field => !field.value.trim());
                        if (next) next.focus();
                        else input.blur();
                    });
                    list.append(pick);
                }
                list.scrollTop = 0;
                list.hidden = !matches.length;
            };
            input.addEventListener('focus', () => { input.select(); suggest(''); });
            input.addEventListener('input', () => suggest(input.value));
            row.addEventListener('focusout', event => {
                if (event.relatedTarget && !row.contains(event.relatedTarget)) list.hidden = true;
            });
            row.addEventListener('keydown', event => {
                if (event.key === 'Escape') list.hidden = true;
            });
        });
        const refresh = () => {
            const balanced = fields.balanced.checked;
            document.getElementById('tour-mode').textContent = balanced
                ? 'Enter players from strongest to weakest. Both pools will total 18. Starting ranks are never saved.'
                : 'Choose four players per net. Each player partners once with everyone on their net.';
            setup.querySelectorAll('[data-net]').forEach((el, i) => {
                el.textContent = balanced ? ['Ranks 1–4', 'Ranks 5–8'][i] : ['Net 1 · Pool B', 'Net 2 · Pool A'][i];
            });
            players.forEach((el, i) => { el.previousElementSibling.textContent = (balanced ? i : i % 4) + 1; });
            const cost = Number(fields.buy_in.value);
            document.getElementById('tour-pot').textContent = cost > 0
                ? '$' + cost * 8 + ' pot · $' + cost * 4 + ' per winner' : 'No buy-in. Play for bragging rights.';
        };
        fields.balanced.addEventListener('change', refresh);
        fields.buy_in.addEventListener('input', refresh);
        setup.querySelector('[data-clear-lineup]').onclick = () => {
            players.forEach(el => { el.value = ''; });
            players[0].focus();
        };
        refresh();
        setup.addEventListener('submit', () => { setup.querySelector('button[type=submit]').disabled = true; });
        window.addEventListener('pageshow', () => { setup.querySelector('button[type=submit]').disabled = false; });
    }
    const live = document.getElementById('tour-live');
    if (!live) return;
    live.addEventListener('click', async event => {
        const button = event.target.closest('[data-share]');
        if (!button) return;
        const schedule = document.getElementById('tour-schedule');
        try {
            await navigator.clipboard.writeText(schedule.value);
            button.textContent = 'Copied';
            setTimeout(() => { button.textContent = 'Copy schedule'; }, 1800);
        } catch {
            schedule.hidden = false;
            schedule.select();
        }
    });
    live.addEventListener('submit', async event => {
        const form = event.target;
        if (!form.matches('[data-change]')) return;
        event.preventDefault();
        if (live.ariaBusy === 'true') return;
        const button = event.submitter || form.querySelector('[name=action]');
        if (button.getAttribute('value') === 'clear' && !confirm('Remove this game from both the tournament and regular doubles stats?')) return;
        if (button.hasAttribute('data-repick') && !confirm('Change this partner and clear later picks?')) return;
        const data = new FormData(form);
        data.set('action', button.getAttribute('value'));
        const parent = form.closest('article');
        const top = parent.getBoundingClientRect().top;
        form.querySelector('[role=alert]')?.remove();
        live.ariaBusy = 'true';
        live.querySelectorAll('button').forEach(el => { el.disabled = true; });
        try {
            const response = await fetch(location.pathname, {
                method: 'POST', body: data, headers: {'X-Scorecard': '1'}
            });
            if (response.redirected) throw new Error('Sign in again and refresh this scorecard.');
            if (!response.ok) throw new Error((await response.json()).error);
            const next = document.createElement('template');
            next.innerHTML = await response.text();
            if (!next.content.querySelector('.tour-banner')) throw new Error('Refresh to check the saved score.');
            // A second net's half-entered scores must survive the first save.
            for (const other of live.querySelectorAll('article[id^=match-]')) {
                const replacement = next.content.getElementById(other.id);
                if (other !== parent && replacement && other.dataset.pairing === replacement.dataset.pairing) {
                    for (const input of other.querySelectorAll('input:not([type=hidden])')) {
                        replacement.querySelector('[name=' + input.name + ']').value = input.value;
                    }
                    if (other.querySelector('details[open]')) replacement.querySelector('details').open = true;
                }
            }
            live.replaceChildren(next.content);
            const updated = document.getElementById(parent.id);
            if (updated) {
                window.scrollBy(0, updated.getBoundingClientRect().top - top);
                updated.tabIndex = -1;
                updated.focus({preventScroll: true});
            }
        } catch (error) {
            const message = document.createElement('p');
            message.setAttribute('role', 'alert');
            message.textContent = error.message || 'Refresh this scorecard to check what saved.';
            form.append(message);
        } finally {
            live.ariaBusy = 'false';
            live.querySelectorAll('button').forEach(el => { el.disabled = false; });
        }
    });
})();
