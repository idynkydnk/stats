(() => {
    const panel = document.querySelector('.pet-characters');
    const list = panel.querySelector('[data-pets]');
    const status = panel.querySelector('[role=status]');
    const name = panel.querySelector('input[type=text]');
    const photo = panel.querySelector('input[type=file]');
    const create = panel.querySelector('[data-create]');
    let timer, busy = false;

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
        let generating = false;
        for (const pet of pets) {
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
            if (pet.ready) button('Add to picture', () => include(pet));
            if (!waiting) button(pet.ready ? 'Remake' : 'Retry', () => load(path + '/generate', 'POST'));
            button('Delete', () => {
                if (confirm('Delete ' + pet.name + ' and its photo? Published pictures will stay the same.')) {
                    load(path, 'DELETE');
                }
            });
            row.append(picture, details);
            list.append(row);
        }
        if (generating && panel.open) timer = setTimeout(() => load(), 5000);
    }

    async function load(url = '/api/pets', method = 'GET', body) {
        if (busy) return;
        clearTimeout(timer);
        busy = true;
        status.textContent = method === 'POST' ? 'Creating character…' : '';
        panel.querySelectorAll('button').forEach(el => el.disabled = true);
        try {
            const response = await fetch(url, {method, body, headers: {Accept: 'application/json'}});
            let data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Could not update pets.');
            if (method === 'DELETE') {
                const result = await fetch('/api/pets');
                if (!result.ok) throw new Error('Could not refresh pets.');
                data = await result.json();
            }
            if (body) name.value = photo.value = '';
            status.textContent = '';
            render(data.pets);
        } catch (error) {
            status.textContent = error.message || 'Could not load pets. Reopen to try again.';
        } finally {
            busy = false;
            panel.querySelectorAll('button').forEach(el => el.disabled = false);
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
        load('/api/pets', 'POST', body);
    };
    panel.addEventListener('toggle', () => {
        if (panel.open) load();
        else clearTimeout(timer);
    });
})();
