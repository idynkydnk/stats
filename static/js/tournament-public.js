(() => {
    const board = document.getElementById('tour-board');
    const status = document.getElementById('tour-status');
    const ended = document.getElementById('tour-ended');
    const live = 'Live · Updates every 10 seconds';
    let pending = false;
    let timer;

    function replaceBoard(fragment) {
        // The current stage moves to the top. Keep a reader in the same section.
        const anchor = [...board.querySelectorAll('h2[id]')].reverse()
            .find(title => title.getBoundingClientRect().top <= 24);
        const top = anchor?.getBoundingClientRect().top;
        const focused = document.activeElement?.matches('nav a') && document.activeElement.hash;
        board.replaceChildren(fragment);
        if (anchor) {
            const next = document.getElementById(anchor.id);
            if (next) window.scrollBy(0, next.getBoundingClientRect().top - top);
        }
        if (focused) board.querySelector('a[href="' + focused + '"]')?.focus({preventScroll: true});
    }

    async function refresh() {
        clearTimeout(timer);
        if (pending || document.hidden || !ended.hidden) return;
        pending = true;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 10000);
        try {
            const version = board.querySelector('[data-version]').dataset.version;
            const response = await fetch(location.pathname + '?since=' + encodeURIComponent(version),
                {cache: 'no-store', signal: controller.signal});
            if (response.status === 404) {
                board.replaceChildren();
                status.hidden = true;
                ended.hidden = false;
                document.title = 'Tournament link unavailable';
                return;
            }
            if (response.status !== 204) {
                if (!response.ok || response.redirected) throw new Error();
                const next = document.createElement('template');
                next.innerHTML = await response.text();
                if (!next.content.querySelector('.tour-banner[data-version]')) throw new Error();
                replaceBoard(next.content);
            }
            if (status.textContent !== live) status.textContent = live;
            delete status.dataset.retrying;
        } catch {
            status.dataset.retrying = 'true';
            status.textContent = 'Showing saved scores · Reconnecting…';
        } finally {
            clearTimeout(timeout);
            pending = false;
            if (!document.hidden && ended.hidden) timer = setTimeout(refresh, 10000);
        }
    }
    status.textContent = live;
    timer = setTimeout(refresh, 10000);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('online', refresh);
    window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
})();
