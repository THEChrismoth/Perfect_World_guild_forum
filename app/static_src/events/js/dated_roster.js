(() => {
    const section = document.querySelector('#dated-roster');
    const filters = section.querySelector('[data-roster-filters]');
    const search = filters.querySelector('input');
    const answer = filters.querySelector('select:not([data-class-filter])');
    const playerClass = filters.querySelector('[data-class-filter]');
    const players = section.querySelectorAll('[data-player]');
    const cards = section.querySelectorAll('.ui-card');

    function filterPlayers() {
        const query = search.value.trim().toLowerCase();
        const status = answer?.value;
        const active = query || status || playerClass.value;
        let count = 0;
        for (const row of players) {
            row.hidden = !row.dataset.player.toLowerCase().includes(query)
                || Boolean(playerClass.value && row.dataset.class !== playerClass.value)
                || Boolean(status && row.querySelector('[data-status]')?.dataset.status !== status);
            if (!row.hidden) count++;
        }
        for (const card of cards) {
            card.hidden = Boolean(active && !card.querySelector('[data-player]:not([hidden])'));
        }
        filters.querySelector('output').textContent = active ? 'Найдено: ' + count : '';
    }

    const openActions = () => section.querySelector('.ev-player-actions[open]');
    section.addEventListener('toggle', event => {
        const actions = event.target;
        if (!actions.matches('.ev-player-actions')) return;
        if (actions.open) {
            const rect = actions.getBoundingClientRect();
            const above = rect.top - 76;
            const below = innerHeight - rect.bottom - 12;
            actions.classList.toggle('ev-open-up', above > below);
            actions.querySelector('form').style.maxHeight = Math.max(above, below) + 'px';
        } else {
            const move = actions.querySelector('.ev-player-move');
            if (move) move.open = false;
            actions.querySelector('form').reset();
        }
    }, true);
    document.addEventListener('focusin', closeOutside);
    document.addEventListener('click', closeOutside);
    function closeOutside(event) {
        const actions = openActions();
        if (actions && !actions.contains(event.target)) actions.open = false;
    }
    document.addEventListener('keydown', event => {
        const actions = openActions();
        if (event.key === 'Escape' && actions) {
            actions.open = false;
            actions.querySelector('summary').focus();
        }
    });

    filters.hidden = false;
    filters.addEventListener('input', filterPlayers);
    filterPlayers();
})();
