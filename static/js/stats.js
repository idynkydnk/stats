// Steam Charts-inspired Stats Page JavaScript

document.addEventListener('DOMContentLoaded', function() {
    document.querySelectorAll('table[data-standings-rows]').forEach(materializeStandings);
    try { initSearch(); } catch (e) { console.error(e); }
    try { initSorting(); } catch (e) { console.error(e); }
    try { initRatingDialog(); } catch (e) { console.error(e); }
    try { initPlayerPageSticky(); } catch (e) { console.error(e); }
});

// Above-fold standings arrive as HTML; the complete remaining rows travel as
// compact data. Build them before initializing search/sort, preserving every
// record, original order, Python rounding, and the current authorized view URL.
function materializeStandings(table) {
    const source = document.getElementById(table.dataset.standingsRows);
    if (!source) return;
    const tbody = table.querySelector('tbody');
    const start = tbody.rows.length;
    const fragment = document.createDocumentFragment();
    JSON.parse(source.textContent).forEach((record, index) => {
        const [name, wins, losses, fraction, rating, ratingLabel, percentageLabel] = record;
        const values = [start + index + 1, name, rating, wins, losses, fraction, wins + losses];
        const classes = ['sr-rank', 'sr-player', 'sr-numeric sr-rating', 'sr-numeric sr-win',
            'sr-numeric sr-loss', 'sr-numeric sr-winpct', 'sr-numeric'];
        const row = document.createElement('tr');
        values.forEach((value, column) => {
            const cell = document.createElement('td');
            cell.className = classes[column];
            if (column === 1) {
                const link = document.createElement('a');
                link.textContent = name;
                link.href = table.dataset.playerUrl.replace('__PLAYER__', encodeURIComponent(name));
                cell.appendChild(link);
            } else {
                cell.dataset.value = value;
                cell.textContent = column === 2 ? ratingLabel : column === 5 ? percentageLabel + '%' : value;
            }
            row.appendChild(cell);
        });
        fragment.appendChild(row);
    });
    tbody.appendChild(fragment);
    source.remove();
    delete table.dataset.standingsRows;
}

function initRatingDialog() {
    const dialog = document.getElementById('sr-rating-dialog');
    if (!dialog) return;

    document.querySelectorAll('.sr-rating-info-btn').forEach(button => {
        button.addEventListener('click', () => dialog.showModal());
    });
    dialog.querySelector('button').addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', event => {
        if (event.target !== dialog) return;
        const rect = dialog.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    });
}

function initSearch() {
    const input = document.getElementById('sr-search');
    if (!input) return;

    const results = document.getElementById('sr-player-results');
    if (!results) {
        // Category pages only filter the players already on the page.
        const tables = document.querySelectorAll('.sr-table');
        const noResults = document.getElementById('sr-no-results');
        input.addEventListener('input', () => filterAllTables(input.value.toLowerCase().trim(), tables, noResults));
        return;
    }

    const clear = document.getElementById('sr-search-clear');
    const status = document.getElementById('sr-search-status');
    let timer;
    let controller;

    function update() {
        clearTimeout(timer);
        if (controller) controller.abort();
        const query = input.value.trim().toLowerCase();
        clear.hidden = !input.value;
        results.replaceChildren();
        document.body.classList.toggle('sr-searching', query.length >= 2);
        if (query.length < 2) {
            status.textContent = query ? 'Type one more character to search all years.' : '';
            return;
        }

        status.textContent = 'Searching all years…';
        controller = new AbortController();
        const { signal } = controller;
        timer = setTimeout(async () => {
            try {
                const url = statsViewURL(`/api/search_all_players?q=${encodeURIComponent(query)}`);
                const response = await fetch(url, { signal });
                if (!response.ok) throw new Error('Search unavailable');
                const players = await response.json();
                if (signal.aborted) return;
                const matches = players.filter(player => player.name.toLowerCase().includes(query));
                status.textContent = matches.length
                    ? `${matches.length === 50 ? 'First 50' : matches.length} ${matches.length === 1 ? 'match' : 'matches'} across all years`
                    : 'No players found. Try a different name.';
                results.replaceChildren(...matches.map(playerSearchLink));
            } catch (error) {
                if (signal.aborted) return;
                status.textContent = 'Couldn’t load players. Check your connection and try again.';
                document.body.classList.remove('sr-searching');
            }
        }, 300);
    }

    function reset() {
        input.value = '';
        update();
        input.focus();
    }

    input.addEventListener('input', update);
    clear.addEventListener('click', reset);
    input.addEventListener('keydown', event => {
        if (event.key === 'Escape' && input.value && !event.isComposing) {
            event.preventDefault();
            reset();
        }
    });
    if (input.value) update();
}

function playerSearchLink(player) {
    const year = player.most_recent_year || player.years[0] || new Date().getFullYear();
    const preferSingles = window.location.pathname.includes('/vollis') && player.has_vollis;
    let route = 'player';
    if (preferSingles || (!player.has_doubles && player.has_vollis)) route = 'vollis_player';
    else if (!player.has_doubles && player.has_other) route = 'other_player';
    let path = `/${route}/${year}/${encodeURIComponent(player.name)}/`;
    if (preferSingles) {
        const format = new URLSearchParams(window.location.search).get('format');
        if (format) path += '?format=' + encodeURIComponent(format);
    }

    const link = document.createElement('a');
    link.className = 'sr-player-result';
    link.href = statsViewURL(path);
    const name = document.createElement('strong');
    name.textContent = player.name;
    const info = document.createElement('span');
    const details = [];
    if (player.has_doubles) details.push('Doubles');
    if (player.has_vollis) details.push('1v1');
    if (player.has_other) details.push('Other');
    if (player.most_recent_year) details.push('Last played ' + player.most_recent_year);
    info.textContent = details.join(' · ');
    link.append(name, info);
    return link;
}

function filterAllTables(query, tables, noResults) {
    let totalVisibleCount = 0;
    
    tables.forEach(table => {
        const tbody = table.querySelector('tbody');
        if (!tbody) return;
        
        const rows = tbody.querySelectorAll('tr');
        
        rows.forEach(row => {
            const playerCell = row.querySelector('.sr-player');
            if (!playerCell) return;
            
            const playerName = playerCell.textContent.toLowerCase();
            const matches = (window.srSearch && window.srSearch.matches)
                ? window.srSearch.matches(playerName, query)
                : (query === '' || playerName.includes(query));
            
            row.style.display = matches ? '' : 'none';
            if (matches) totalVisibleCount++;
        });
    });
    
    // Show/hide no results message
    if (noResults) {
        if (totalVisibleCount === 0 && query) {
            noResults.classList.add('visible');
        } else {
            noResults.classList.remove('visible');
        }
    }
}

// ============================================
// TABLE SORTING
// ============================================
const tableSortState = new WeakMap();

function initSorting() {
    document.querySelectorAll('table').forEach(initTableSorting);
}

function initTableSorting(table) {
    if (!table || table.dataset.sortReady === '1') return;

    const headers = table.querySelectorAll('th[data-sort]');
    if (!headers.length) return;

    table.dataset.sortReady = '1';
    const state = { column: -1, direction: 'desc' };
    tableSortState.set(table, state);

    headers.forEach((header) => {
        header.tabIndex = 0;
        header.addEventListener('keydown', function(e) {
            if (e.target !== this || (e.key !== 'Enter' && e.key !== ' ')) return;
            e.preventDefault();
            this.click();
        });
        header.addEventListener('click', function(e) {
            if (e.target.closest('.sr-rating-info-btn')) return;

            const columnIndex = this.cellIndex;
            const isNumeric = this.classList.contains('sr-numeric');
            const st = tableSortState.get(table);

            if (st.column === columnIndex) {
                st.direction = st.direction === 'asc' ? 'desc' : 'asc';
            } else {
                st.column = columnIndex;
                st.direction = isNumeric ? 'desc' : 'asc';
            }

            sortTable(table, columnIndex, st.direction, isNumeric);
            updateSortIndicators(headers, this, st.direction);
        });
    });

    // Preserve server ordering while moving unknown players below named players.
    const playerColumn = playerNameColumnIndex(table);
    const rows = table.querySelectorAll('tbody tr');
    if (Array.from(rows).some(row => rowIsUnknownPlayer(row, playerColumn))) {
        sortTable(table, -1, 'asc', false);
    }

    // Show the default-sort indicator without reordering (keeps server order)
    const defaultKey = table.dataset.defaultSort;
    if (defaultKey) {
        const defaultHeader = table.querySelector('th[data-sort="' + defaultKey + '"]');
        if (defaultHeader) {
            state.column = defaultHeader.cellIndex;
            state.direction = table.dataset.defaultDir || (defaultHeader.classList.contains('sr-numeric') ? 'desc' : 'asc');
            updateSortIndicators(headers, defaultHeader, state.direction);
        }
    }
}

// ~2.5% of games (games // 40), slowed for huge totals via 0.9*sqrt. Same bar for partners and opponents.
function playerMatchupMinGames(playerGames) {
    if (!playerGames) return 1;
    return Math.max(1, Math.min(
        Math.floor(playerGames / 40),
        Math.round(0.9 * Math.sqrt(playerGames))
    ));
}

function cellNumericValue(row, cellIndex) {
    if (cellIndex < 0 || !row.cells[cellIndex]) return NaN;
    const cell = row.cells[cellIndex];
    const raw = cell.dataset.value !== undefined ? cell.dataset.value : cell.textContent.trim();
    const n = parseFloat(raw);
    return isNaN(n) ? NaN : n;
}

function findSortColumnIndex(table, sortKey) {
    const headers = table.querySelectorAll('th[data-sort], th[data-column]');
    for (let i = 0; i < headers.length; i++) {
        if ((headers[i].dataset.column || headers[i].dataset.sort) === sortKey) return headers[i].cellIndex;
    }
    return -1;
}

function playerNameColumnIndex(table) {
    for (const key of ['partner', 'opponent', 'player', 'name']) {
        const index = findSortColumnIndex(table, key);
        if (index >= 0) return index;
    }
    return -1;
}

function rowIsUnknownPlayer(row, playerColumn) {
    const cell = row.cells[playerColumn];
    if (!cell) return false;
    const name = cell.querySelector('a') || cell;
    return /^\?+$/.test(name.textContent.normalize('NFKC').replace(/\s/g, ''));
}

function rowGamesPlayed(table, row) {
    if (row.dataset.games !== undefined && row.dataset.games !== '') {
        const fromAttr = parseFloat(row.dataset.games);
        if (!isNaN(fromAttr)) return fromAttr;
    }
    const gamesIdx = findSortColumnIndex(table, 'games');
    if (gamesIdx >= 0) {
        const games = cellNumericValue(row, gamesIdx);
        if (!isNaN(games)) return games;
    }
    const wins = cellNumericValue(row, findSortColumnIndex(table, 'wins'));
    const losses = cellNumericValue(row, findSortColumnIndex(table, 'losses'));
    const ties = cellNumericValue(row, findSortColumnIndex(table, 'ties'));
    if (!isNaN(wins) && !isNaN(losses)) return wins + losses + (isNaN(ties) ? 0 : ties);
    return 0;
}

// Tiny samples (1–3 games) always rank below mid-size below-min rows.
const MATCHUP_TINY_MAX_GAMES = 3;

function rowMeetsMin(table, row, winPctMinGames) {
    if (row.dataset.meetsMin === '1') return true;
    if (row.dataset.meetsMin === '0') return false;
    return rowGamesPlayed(table, row) >= winPctMinGames;
}

function matchupSampleTier(games, winPctMinGames) {
    if (games >= winPctMinGames) return 0;
    if (games > MATCHUP_TINY_MAX_GAMES) return 1;
    return 2;
}

function rowSampleTier(table, row, winPctMinGames) {
    if (row.dataset.sampleTier !== undefined && row.dataset.sampleTier !== '') {
        const fromAttr = parseInt(row.dataset.sampleTier, 10);
        if (!isNaN(fromAttr)) return fromAttr;
    }
    return matchupSampleTier(rowGamesPlayed(table, row), winPctMinGames);
}

function winPctMinGamesForTable(table, rows) {
    const fromAttr = parseInt(table.dataset.winpctMinGames || '', 10);
    if (!isNaN(fromAttr) && fromAttr > 0) return fromAttr;
    return playerMatchupMinGames(parseInt(table.dataset.playerGames || '', 10));
}

function applyCollapsedRows(rows, collapseLimit) {
    rows.forEach((row, i) => {
        if (i >= collapseLimit) row.classList.add('sr-hidden');
        else row.classList.remove('sr-hidden');
    });
}

// Expand only on demand. The payload contains every remaining matchup, so
// sorting still includes the complete history, including below-fold players.
function materializeMatchups(table) {
    if (!table || !table.dataset.matchupRows) return;
    const source = document.getElementById(table.dataset.matchupRows);
    const tbody = table.querySelector('tbody');
    if (!source || !tbody) return;
    const records = JSON.parse(source.textContent);
    const fragment = document.createDocumentFragment();
    const start = tbody.querySelectorAll('tr').length;
    records.forEach((record, index) => {
        const [name, percentage, wins, losses, games, meetsMin, tier, label] = record;
        const row = document.createElement('tr');
        row.className = 'sr-hidden';
        row.dataset.games = games;
        row.dataset.meetsMin = meetsMin;
        row.dataset.sampleTier = tier;
        const values = [start + index + 1, name, percentage, wins, losses];
        values.forEach((value, column) => {
            const cell = document.createElement('td');
            if (column === 1) {
                const link = document.createElement('a');
                link.href = table.dataset.playerUrl.replace('__PLAYER__', encodeURIComponent(name));
                link.textContent = name;
                cell.appendChild(link);
            } else {
                cell.dataset.value = value;
                cell.textContent = column === 2 ? label + '%' : value;
                cell.className = column === 0 ? 'sr-rank' : column === 3 ? 'sr-win' : column === 4 ? 'sr-loss' : '';
            }
            row.appendChild(cell);
        });
        fragment.appendChild(row);
    });
    tbody.appendChild(fragment);
    source.remove();
    delete table.dataset.matchupRows;
}

function sortTable(table, columnIndex, direction, isNumeric) {
    materializeMatchups(table);
    const tbody = table.querySelector('tbody');
    if (!tbody) return;

    const dataRows = Array.from(tbody.querySelectorAll('tr'));
    const wasCollapsed = dataRows.some((row) => row.classList.contains('sr-hidden'));
    const collapseLimit = parseInt(table.dataset.collapseLimit || '5', 10);
    const sortHeader = table.querySelectorAll('th')[columnIndex];
    const sortKey = sortHeader ? sortHeader.dataset.sort : '';
    const winPctMinGames = winPctMinGamesForTable(table, dataRows);

    const playerColumn = playerNameColumnIndex(table);
    dataRows.sort((a, b) => {
        const unknownOrder = Number(rowIsUnknownPlayer(a, playerColumn))
            - Number(rowIsUnknownPlayer(b, playerColumn));
        if (unknownOrder) return unknownOrder;
        const aCell = a.cells[columnIndex];
        const bCell = b.cells[columnIndex];
        if (!aCell || !bCell) return 0;

        let aVal = aCell.dataset.value !== undefined ? aCell.dataset.value : aCell.textContent.trim();
        let bVal = bCell.dataset.value !== undefined ? bCell.dataset.value : bCell.textContent.trim();

        if (isNumeric) {
            aVal = parseFloat(aVal);
            bVal = parseFloat(bVal);
            if (isNaN(aVal)) aVal = 0;
            if (isNaN(bVal)) bVal = 0;

            if (sortKey === 'winpct') {
                const aGames = rowGamesPlayed(table, a);
                const bGames = rowGamesPlayed(table, b);
                const aTier = rowSampleTier(table, a, winPctMinGames);
                const bTier = rowSampleTier(table, b, winPctMinGames);
                if (aTier !== bTier) return aTier - bTier;
                // Within each band: win% first, then games as tiebreaker.
                if (aVal !== bVal) {
                    return direction === 'asc' ? aVal - bVal : bVal - aVal;
                }
                return bGames - aGames;
            }

            return direction === 'asc' ? aVal - bVal : bVal - aVal;
        }

        aVal = String(aVal).toLowerCase();
        bVal = String(bVal).toLowerCase();
        if (direction === 'asc') {
            return aVal.localeCompare(bVal);
        }
        return bVal.localeCompare(aVal);
    });

    dataRows.forEach((row) => tbody.appendChild(row));

    let rank = 0;
    dataRows.forEach((row) => {
        rank += 1;
        const rankCell = row.querySelector('.sr-rank');
        if (rankCell) {
            rankCell.textContent = rank;
            if (table.classList.contains('sr-table')) {
                rankCell.className = 'sr-rank';
                if (rank === 1) rankCell.classList.add('sr-rank-1');
                else if (rank === 2) rankCell.classList.add('sr-rank-2');
                else if (rank === 3) rankCell.classList.add('sr-rank-3');
            }
        }
    });

    if (wasCollapsed) {
        applyCollapsedRows(dataRows, collapseLimit);
    }
}

function updateSortIndicators(headers, activeHeader, direction) {
    headers.forEach((header) => {
        header.setAttribute('aria-sort', header === activeHeader
            ? (direction === 'asc' ? 'ascending' : 'descending') : 'none');
        const arrow = header.querySelector('.sr-sort-arrow');
        if (!arrow) return;

        if (header === activeHeader) {
            header.classList.add('sr-sorted');
            arrow.textContent = direction === 'asc' ? '▲' : '▼';
        } else {
            header.classList.remove('sr-sorted');
            arrow.textContent = '▼';
        }
    });
}

window.initStatsSorting = initSorting;

// ============================================
// PLAYER PAGE STICKY NAME/FACE + SECTION HEADS
// ============================================
// Desktop: CSS position:sticky is reliable.
// Mobile/iOS: sticky slides away while scrolling; pin with position:fixed
// instead, using a scroll listener (not IO — URL-bar resize makes IO flicker).
function initPlayerPageSticky() {
    const header = document.querySelector('.sr-player-header');
    if (!header) return;

    const root = document.documentElement;
    const sections = document.querySelectorAll('.sr-player-section');
    const needsFixedPin = window.matchMedia('(hover: none) and (pointer: coarse)').matches
        || window.matchMedia('(max-width: 768px)').matches;

    function measureSectionOffsets() {
        sections.forEach((section) => {
            const title = section.querySelector('.sr-section-title');
            if (!title) return;
            // Force layout after compact class/padding changes before measuring.
            void title.offsetHeight;
            const h = title.getBoundingClientRect().height;
            // Floor + thead's -2px overlap keeps the sticky seam sealed.
            section.style.setProperty(
                '--sr-section-title-h',
                Math.max(1, Math.floor(h)) + 'px'
            );
        });
    }

    function publishStickyHeight(h) {
        root.style.setProperty('--sr-player-sticky-h', h + 'px');
    }

    function measureHeaderHeight() {
        void header.offsetHeight;
        return Math.ceil(header.getBoundingClientRect().height);
    }

    function setPinnedChrome(pinned) {
        if (pinned) root.classList.add('sr-player-pinned');
        else root.classList.remove('sr-player-pinned');
    }

    const homeParent = header.parentNode;
    const sentinel = document.createElement('div');
    sentinel.className = 'sr-player-sticky-sentinel';
    sentinel.setAttribute('aria-hidden', 'true');
    homeParent.insertBefore(sentinel, header);

    // Desktop keeps pure sticky; tighten section/table chrome once stuck.
    if (!needsFixedPin) {
        function updateDesktopPinned() {
            const stuck = sentinel.getBoundingClientRect().top < 0;
            setPinnedChrome(stuck);
            publishStickyHeight(measureHeaderHeight());
            measureSectionOffsets();
        }

        let ticking = false;
        function onScroll() {
            if (ticking) return;
            ticking = true;
            window.requestAnimationFrame(function() {
                ticking = false;
                updateDesktopPinned();
            });
        }

        publishStickyHeight(measureHeaderHeight());
        measureSectionOffsets();
        window.addEventListener('scroll', onScroll, { passive: true });
        window.addEventListener('resize', function() {
            publishStickyHeight(measureHeaderHeight());
            measureSectionOffsets();
            updateDesktopPinned();
        });
        updateDesktopPinned();
        return;
    }

    const spacer = document.createElement('div');
    spacer.className = 'sr-player-sticky-spacer';
    spacer.setAttribute('aria-hidden', 'true');
    homeParent.insertBefore(spacer, header.nextSibling);

    // Spacer must match the in-flow header height. Never resize it while pinned —
    // remasuring on scroll (Safari URL bar) was yanking the page back to the top.
    let flowHeight = measureHeaderHeight();
    publishStickyHeight(flowHeight);

    function setPinned(pinned) {
        const isPinned = header.classList.contains('is-fixed');
        if (pinned === isPinned) return;

        // Preserve scroll across DOM reparent — iOS can otherwise jump to top.
        const scrollY = window.scrollY || window.pageYOffset || 0;

        if (pinned) {
            flowHeight = measureHeaderHeight();
            header.classList.add('is-fixed');
            setPinnedChrome(true);
            // Reparent to <body> so iOS can't treat fixed as scrolling with a container.
            document.body.appendChild(header);
            spacer.style.height = flowHeight + 'px';
            publishStickyHeight(measureHeaderHeight());
        } else {
            header.classList.remove('is-fixed');
            setPinnedChrome(false);
            homeParent.insertBefore(header, spacer);
            spacer.style.height = '0px';
            flowHeight = measureHeaderHeight();
            publishStickyHeight(flowHeight);
        }
        measureSectionOffsets();
        // Remeasure next frame after pin padding/safe-area settles.
        window.requestAnimationFrame(function() {
            publishStickyHeight(measureHeaderHeight());
            measureSectionOffsets();
        });

        if ((window.scrollY || window.pageYOffset || 0) !== scrollY) {
            window.scrollTo(0, scrollY);
        }
    }

    function updatePinFromScroll() {
        const top = sentinel.getBoundingClientRect().top;
        const isPinned = header.classList.contains('is-fixed');
        if (isPinned) {
            // Wide hysteresis so slow scrolls / URL-bar resize don't unpin/repin.
            if (top > 24) setPinned(false);
        } else if (top < 0) {
            setPinned(true);
        }
    }

    let ticking = false;
    function onScroll() {
        if (ticking) return;
        ticking = true;
        window.requestAnimationFrame(function() {
            ticking = false;
            updatePinFromScroll();
        });
    }

    // Capture scroll on documentElement too — iOS sometimes scrolls the root, not window.
    window.addEventListener('scroll', onScroll, { passive: true });
    document.addEventListener('scroll', onScroll, { passive: true, capture: true });
    window.addEventListener('resize', function() {
        if (header.classList.contains('is-fixed')) {
            // Keep spacer stable; only refresh sticky offsets for section heads.
            publishStickyHeight(measureHeaderHeight());
        } else {
            flowHeight = measureHeaderHeight();
            publishStickyHeight(flowHeight);
        }
        measureSectionOffsets();
        updatePinFromScroll();
    });

    measureSectionOffsets();
    updatePinFromScroll();
}
window.initPlayerPageSticky = initPlayerPageSticky;

function toggleRows(tbodyId, btn, limit) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;

    const table = tbody.closest('table');
    materializeMatchups(table);
    const maxRows = limit || parseInt((table && table.dataset.collapseLimit) || '5', 10);
    const rows = Array.from(tbody.querySelectorAll('tr'));
    const hidden = tbody.querySelectorAll('.sr-hidden');
    if (!btn.dataset.expandLabel) btn.dataset.expandLabel = btn.textContent;

    if (hidden.length > 0) {
        hidden.forEach((row) => row.classList.remove('sr-hidden'));
        btn.textContent = 'Show less';
        return;
    }

    applyCollapsedRows(rows, maxRows);
    btn.textContent = btn.dataset.expandLabel;
}
window.toggleRows = toggleRows;

function toggleCardRows(tbodyId, btn, limit) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;
    const maxRows = limit || 5;
    const hidden = tbody.querySelectorAll('.sr-hidden');
    if (!btn.dataset.expandLabel) btn.dataset.expandLabel = btn.textContent;
    if (hidden.length > 0) {
        hidden.forEach(row => row.classList.remove('sr-hidden'));
        btn.textContent = 'Show less';
    } else {
        tbody.querySelectorAll('tr').forEach((row, i) => {
            if (i >= maxRows) row.classList.add('sr-hidden');
        });
        btn.textContent = btn.dataset.expandLabel;
    }
}
