(function() {
    var menuToggle = document.getElementById('menu-toggle');
    var menuClose = document.getElementById('menu-close');
    var menuOverlay = document.getElementById('menu-overlay');
    var menuSidebar = document.getElementById('menu-sidebar');

    if (menuToggle && menuSidebar) {
        function openMenu() {
            menuOverlay.classList.add('active');
            menuSidebar.classList.add('active');
            menuToggle.classList.add('active');
            menuToggle.setAttribute('aria-expanded', 'true');
            if (menuClose) menuClose.focus();
        }
        function closeMenu() {
            menuOverlay.classList.remove('active');
            menuSidebar.classList.remove('active');
            menuToggle.classList.remove('active');
            menuToggle.setAttribute('aria-expanded', 'false');
            menuToggle.focus();
        }
        document.addEventListener('keydown', function(event) {
            if (!menuSidebar.classList.contains('active')) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                closeMenu();
            }
            if (event.key === 'Tab') {
                var items = Array.from(menuSidebar.querySelectorAll('a[href], button, summary, input, select, [tabindex="0"]')).filter(function(item) { return !item.disabled && item.getClientRects().length; });
                var first = items[0], last = items[items.length - 1];
                if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
                else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
            }
        });
        menuToggle.addEventListener('click', function() {
            if (menuSidebar.classList.contains('active')) closeMenu();
            else openMenu();
        });
        if (menuClose) menuClose.addEventListener('click', closeMenu);
        if (menuOverlay) menuOverlay.addEventListener('click', closeMenu);
        document.querySelectorAll('.menu-list a').forEach(function(link) {
            link.addEventListener('click', closeMenu);
        });
    }

    document.addEventListener('DOMContentLoaded', function() {
        var tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
        var savedTimezone = document.querySelector('meta[name="stats-timezone"]');
        if (tz && (!savedTimezone || savedTimezone.content !== tz)) {
            fetch('/api/set_timezone', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({timezone: tz})
            }).then(function(response) {
                var renderedDay = document.querySelector('meta[name="stats-today-date"]');
                if (!response.ok || !renderedDay) return;
                var now = new Date();
                var localDay = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
                if (renderedDay.content === localDay) return;
                // Correct a first visit rendered before the browser's zone was
                // known. Do not reload forms or loop when cookies are blocked.
                var key = 'stats-timezone-reload';
                var value = tz + ':' + localDay;
                try {
                    if (sessionStorage.getItem(key) === value) return;
                    sessionStorage.setItem(key, value);
                } catch (error) { return; }
                window.location.reload();
            }).catch(function() {});
        }
    });
})();

(() => {
    for (const tree of document.querySelectorAll('.sr-location-tree')) {
        const header = tree.closest('details.sr-header-location');
        for (const button of tree.querySelectorAll('.sr-location-row button')) {
            const row = button.parentElement;
            const children = row.nextElementSibling;
            function expand(open) {
                children.hidden = !open;
                button.setAttribute('aria-expanded', String(open));
            }
            function reset() { expand(!!children.querySelector('a[aria-current]')); }
            reset();
            button.addEventListener('click', () => expand(children.hidden));
            row.addEventListener('pointerenter', event => {
                if (event.pointerType === 'mouse') expand(true);
            });
            tree.closest('details')?.addEventListener('toggle', reset);
        }
        if (!header) continue;
        const close = event => {
            if (header.open && !header.contains(event.target)) header.open = false;
        };
        document.addEventListener('click', close);
        document.addEventListener('focusin', close);
        header.addEventListener('keydown', event => {
            if (event.key !== 'Escape') return;
            header.open = false;
            header.querySelector('summary').focus();
        });
    }
})();
