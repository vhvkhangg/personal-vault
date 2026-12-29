document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('review-mails-form');
    if (!form) return;

    let dirty = form.hasAttribute('data-changed');
    let submitting = false;

    function hasTickedRow() {
        return form.querySelector('input[type="checkbox"][name^="pick_"]:checked') !== null;
    }

    function onEdit(event) {
        submitting = false;
        dirty = true;
        const control = event.target;
        if (
            !(control instanceof HTMLSelectElement || control instanceof HTMLInputElement) ||
            !control.dataset.mailPick
        ) {
            return;
        }
        if (!control.value.trim()) return;
        const pick = form.elements.namedItem(control.dataset.mailPick);
        if (pick instanceof HTMLInputElement) {
            pick.checked = true;
        }
    }

    form.addEventListener('change', onEdit);
    form.addEventListener('input', onEdit);
    document.addEventListener('submit', (event) => {
        if (
            event.target === form ||
            (event.target instanceof HTMLFormElement &&
                event.target.hasAttribute('data-privacy-lock'))
        ) {
            submitting = true;
        }
    });
    window.addEventListener('pageshow', () => {
        submitting = false;
    });
    window.addEventListener('beforeunload', (event) => {
        if (window.pvPrivacyLeaving || submitting) return;
        if (dirty || hasTickedRow()) {
            event.preventDefault();
        }
    });
});
