(() => {
    const section = document.querySelector('#dated-roster');
    const filters = section.querySelector('[data-roster-filters]');
    const search = filters.querySelector('input');
    const answer = filters.querySelector('select');
    const players = section.querySelectorAll('[data-player]');
    const cards = section.querySelectorAll('.ui-card');

    function filterPlayers() {
        const query = search.value.trim().toLowerCase();
        const status = answer?.value;
        let count = 0;
        for (const row of players) {
            row.hidden = !row.dataset.player.toLowerCase().includes(query)
                || Boolean(status && row.querySelector('[data-status]')?.dataset.status !== status);
            if (!row.hidden) count++;
        }
        for (const card of cards) {
            card.hidden = Boolean((query || status) && !card.querySelector('[data-player]:not([hidden])'));
        }
        filters.querySelector('output').textContent = query || status ? 'Найдено: ' + count : '';
    }

    filters.hidden = false;
    filters.addEventListener('input', filterPlayers);
    filterPlayers();
})();
