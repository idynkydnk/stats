document.querySelectorAll('.pet-characters').forEach(panel => {
    if (panel.dataset.initialized) return;
    panel.dataset.initialized = 'true';
    const list = panel.querySelector('[data-pets]');
    const status = panel.querySelector('[role=status]');
    const name = panel.querySelector('input[type=text]');
    const photo = panel.querySelector('input[type=file]');
    const create = panel.querySelector('[data-create]');
    const add = panel.querySelector('[data-add-pet]');
    const saved = panel.querySelector('[data-saved-pets]');
    let timer, busy = false;
    let revision = 0;

    function link(pet, player) {
        if (player && pet.player_name &&
            !confirm('Move ' + pet.name + ' from ' + pet.player_name + ' to ' + player + '?')) return;
        return load('/api/pets/' + pet.id + '/player', 'PUT', JSON.stringify({player_name: player}));
    }

    function include(pet) {
        const prompt = document.getElementById(panel.dataset.prompt);
        const text = prompt.value.trimEnd();
        prompt.value = (text ? text + '\n' : '') + 'Include ' + pet.name + ' in the picture.';
        prompt.dispatchEvent(new Event('input', {bubbles: true}));
        prompt.focus();
        prompt.setSelectionRange(prompt.value.length, prompt.value.length);
    }

    function render(pets) {
        list.replaceChildren();
        saved?.replaceChildren();
        const player = panel.dataset.player;
        let generating = false;
        for (const pet of pets) {
            if (player && pet.player_name?.toLowerCase() !== player.toLowerCase()) {
                const button = document.createElement('button');
                button.type = 'button';
                button.textContent = pet.player_name ? 'Move ' + pet.name + ' from ' + pet.player_name : 'Add ' + pet.name;
                button.onclick = () => link(pet, player);
                saved.append(button);
                continue;
            }
            const path = '/api/pets/' + pet.id;
            const row = document.createElement('article');
            const picture = document.createElement('img');
            picture.src = path + '/picture?v=' + pet.job_id + '-' + pet.status;
            picture.alt = pet.name;
            const details = document.createElement('div');
            const title = document.createElement('strong');
            title.textContent = pet.name;
            const state = document.createElement('small');
            const waiting = ['pending', 'running'].includes(pet.status);
            generating ||= waiting;
            state.textContent = waiting ? 'Creating character… You can come back later.' :
                (pet.error || (pet.ready ? 'Ready to use' : 'Try creating this pet again.'));
            details.append(title, state);
            function button(label, action) {
                const el = document.createElement('button');
                el.type = 'button';
                el.textContent = label;
                el.onclick = action;
                details.append(el);
            }
            if (player) {
                button('Remove from profile', () => link(pet, null));
            } else {
                if (pet.player_name) title.textContent += ' · ' + pet.player_name;
                if (pet.ready) button('Add to picture', () => include(pet));
            }
            if (!waiting) button(pet.ready ? 'Remake' : 'Retry', () => load(path + '/generate', 'POST'));
            if (!player) button('Delete', () => {
                if (confirm('Delete ' + pet.name + ' and its photo? Published pictures will stay the same.')) {
                    load(path, 'DELETE');
                }
            });
            row.append(picture, details);
            list.append(row);
        }
        if (generating && (player || panel.open)) timer = setTimeout(() => load(), 5000);
    }

    async function load(url = '/api/pets', method = 'GET', body) {
        if (busy || (add && !panel.dataset.player)) return;
        const requested = revision;
        clearTimeout(timer);
        busy = true;
        status.textContent = method === 'POST' ? 'Creating character…' : '';
        panel.querySelectorAll('button').forEach(el => el.disabled = true);
        try {
            const headers = {Accept: 'application/json'};
            if (method === 'PUT') headers['Content-Type'] = 'application/json';
            const response = await fetch(url, {method, body, headers});
            let data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Could not update pets.');
            if (method === 'DELETE') {
                const result = await fetch('/api/pets');
                if (!result.ok) throw new Error('Could not refresh pets.');
                data = await result.json();
            }
            if (requested !== revision) return;
            if (body) {
                name.value = photo.value = '';
                if (add) add.open = false;
            }
            status.textContent = '';
            render(data.pets);
        } catch (error) {
            if (requested === revision) status.textContent = error.message || 'Could not load pets. Reopen to try again.';
        } finally {
            if (requested === revision) {
                busy = false;
                panel.querySelectorAll('button').forEach(el => el.disabled = false);
            }
        }
    }

    name.onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
    create.onclick = () => {
        if (!name.value.trim() || !photo.files.length) {
            status.textContent = 'Enter a name and choose a pet photo.';
            return;
        }
        const body = new FormData();
        body.append('name', name.value.trim());
        body.append('photo', photo.files[0]);
        if (add) body.append('player_name', panel.dataset.player);
        return load('/api/pets', 'POST', body);
    };
    function changePlayer() {
        // The same modal edits many players. Never show a prior player's drafts or replies.
        revision++;
        clearTimeout(timer);
        busy = false;
        create.disabled = false;
        add.open = false;
        name.value = photo.value = status.textContent = '';
        list.replaceChildren();
        saved.replaceChildren();
        if (panel.dataset.player) load();
    }
    if (add) {
        panel.addEventListener('player-change', changePlayer);
        changePlayer();
    } else panel.addEventListener('toggle', () => {
        if (panel.open) load();
        else clearTimeout(timer);
    });
});
