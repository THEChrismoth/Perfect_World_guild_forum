(() => {
    const labels = {yes: 'Приду', no: 'Не приду', maybe: 'Не знаю', none: 'Не ответил'};
    const date = document.querySelector('#roster-date');
    const form = document.querySelector('[data-roster]');
    const search = document.querySelector('#player-search');
    const filter = document.querySelector('#answer-filter');
    const sort = document.querySelector('#answer-sort');
    const unavailable = document.querySelector('[data-unavailable]');
    const leader = form?.querySelector('#id_leader');
    const options = [...document.querySelectorAll('[data-player-option]')];

    function updateList() {
        if (!form) return;
        const query = search.value.trim().toLocaleLowerCase('ru');
        let filled = leader ? Number(Boolean(leader.value)) : 1;
        let visible = 0;
        for (const option of options) {
            const input = option.querySelector('input');
            const isLeader = input.value === leader?.value;
            if (isLeader) input.checked = false;
            if (input.checked) filled++;
            const status = option.querySelector('[data-answer]')?.dataset.status;
            option.hidden = input.disabled || isLeader || !option.textContent.toLocaleLowerCase('ru').includes(query)
                || Boolean(filter?.value && filter.value !== status);
            if (!option.hidden) visible++;
        }
        form.querySelector('[data-empty]').hidden = visible > 0;
        form.querySelector('[data-filled]').textContent = 'Занято ' + filled + ' / ' + form.dataset.size;
    }

    function sortPlayers() {
        if (!sort) return;
        const priority = ['yes', 'maybe', 'none', 'no'];
        const rank = option => {
            if (option.querySelector('input').defaultChecked) return -1;
            if (sort.value === 'name') return 0;
            return priority.indexOf(option.querySelector('[data-answer]').dataset.status);
        };
        const collator = new Intl.Collator('ru', {sensitivity: 'base', numeric: true});
        const ordered = [...options].sort((a, b) => rank(a) - rank(b) || collator.compare(
            a.querySelector('strong').textContent, b.querySelector('strong').textContent
        ));
        const list = document.querySelector('#player-options');
        ordered.forEach((option, i) => {
            if (list.children[i] !== option) list.insertBefore(option, list.children[i]);
        });
    }

    function render(answers) {
        for (const el of document.querySelectorAll('[data-answer]')) {
            const input = el.closest('[data-player-option]')?.querySelector('input');
            if (input && unavailable) {
                input.disabled = !Object.hasOwn(answers, el.dataset.answer);
                if (input.disabled) {
                    if (input.checked) unavailable.hidden = false;
                    input.checked = false;
                    el.textContent = '';
                    delete el.dataset.status;
                    continue;
                }
            }
            const status = answers[el.dataset.answer] || 'none';
            el.dataset.status = status;
            el.textContent = labels[status];
        }
        for (const bar of document.querySelectorAll('[data-counts]')) {
            const card = bar.closest('.ev-party');
            bar.replaceChildren();
            for (const [status, label] of Object.entries(labels)) {
                const count = card.querySelectorAll('[data-answer][data-status="' + status + '"]').length;
                const item = document.createElement('span');
                item.dataset.status = status;
                item.textContent = String(count);
                item.title = label;
                item.setAttribute('aria-label', label + ' ' + count);
                bar.append(item);
            }
        }
        for (const link of document.querySelectorAll('[data-edit-party]')) {
            const url = new URL(link.href);
            url.searchParams.set('date', date.value);
            link.href = url;
        }
        sortPlayers();
        updateList();
    }

    search?.addEventListener('input', updateList);
    sort?.addEventListener('change', sortPlayers);
    form?.addEventListener('change', updateList);
    if (!date) return updateList();
    const message = document.querySelector('[data-sync]');
    let current = date.value;
    let pending;
    async function refresh() {
        pending?.abort();
        pending = new AbortController();
        const id = date.value;
        const url = new URL(date.dataset.url, location.origin);
        url.searchParams.set('date', id);
        url.searchParams.set('answers', '1');
        try {
            const response = await fetch(url, {signal: pending.signal, cache: 'no-store'});
            if (!response.ok) throw new Error();
            const answers = await response.json();
            if (id !== date.value) return;
            current = id;
            const page = new URL(location.href);
            page.searchParams.set('date', id);
            history.replaceState(null, '', page);
            render(answers);
            message.textContent = 'Обновлено ' + new Date().toLocaleTimeString('ru');
        } catch (error) {
            if (error.name === 'AbortError') return;
            date.value = current;
            message.textContent = 'Не удалось обновить ответы. Показаны предыдущие данные.';
        }
    }
    render(JSON.parse(document.querySelector('#roster-answers').textContent));
    date.addEventListener('change', refresh);
    setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
