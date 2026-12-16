(() => {
    const panel = document.querySelector('.gm-panel');
    if (!panel) return;
    const switches = [...panel.querySelectorAll('input[type=checkbox]')];
    const reset = panel.querySelector('.gm-reset');
    const status = panel.querySelector('.gm-status');
    const save = panel.querySelector('input[type=submit]');
    const update = () => {
        const enabled = switches.filter(input => input.checked).length;
        const dirty = switches.some(input => input.checked !== input.defaultChecked);
        panel.querySelector('.gm-count strong').textContent = enabled + ' из ' + switches.length;
        reset.hidden = !dirty;
        status.textContent = dirty ? 'Есть несохранённые изменения' : 'Настройки сохранены';
        save.disabled = !dirty;
    };
    panel.addEventListener('change', update);
    panel.closest('form').addEventListener('reset', () => requestAnimationFrame(update));
    window.addEventListener('pageshow', update);
    update();
})();
