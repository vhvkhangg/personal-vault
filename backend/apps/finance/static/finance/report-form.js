document.addEventListener('DOMContentLoaded', () => {
    const kind = document.getElementById('report-kind');
    const form = kind && kind.closest('form');
    if (!kind || !form) return;

    const groups = form.querySelectorAll('[data-report-kind]');

    function showFields() {
        for (const group of groups) {
            const active = group.dataset.reportKind === kind.value;
            group.hidden = !active;
            for (const input of group.querySelectorAll('input, select')) {
                input.disabled = !active;
            }
        }
    }

    kind.addEventListener('change', showFields);
    window.addEventListener('pageshow', showFields);
    showFields();
});
