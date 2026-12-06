(() => {
    const picker = document.querySelector('.arena-class-picker');
    const summary = picker.querySelector('summary');
    const selection = picker.querySelector('#arena-selected-classes');

    picker.addEventListener('change', () => {
        const checked = picker.querySelectorAll('input:checked');
        const names = Array.from(checked, input => input.labels[0].textContent.trim());
        selection.textContent = names.join(', ') || 'Все классы';
    });
    picker.addEventListener('keydown', event => {
        if (event.key === 'Escape' && picker.open) {
            picker.open = false;
            summary.focus();
        }
    });
    document.addEventListener('click', event => {
        if (picker.open && !picker.contains(event.target)) picker.open = false;
    });
})();
