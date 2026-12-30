// The page of a new collection: shows the conditions or the table of items, whichever belongs
// to "Cách xếp mục", and does not send the boxes of the other one.
document.addEventListener('DOMContentLoaded', () => {
    const choices = document.querySelectorAll('input[name="filling"]');
    const conditions = document.querySelector('fieldset.filled-conditions');
    const items = document.getElementById('items-group');
    if (!choices.length || !conditions || !items) return;

    function showPart(part, shown) {
        part.hidden = !shown;
        // The hidden inputs are always sent: Django refuses the table without them.
        for (const box of part.querySelectorAll('input:not([type="hidden"]), select, textarea')) {
            box.disabled = !shown;
        }
    }

    function showChosen() {
        const chosen = document.querySelector('input[name="filling"]:checked');
        const filled = chosen !== null && chosen.value === 'by_conditions';
        showPart(conditions, filled);
        showPart(items, !filled);
    }

    // A refused page also keeps the part the refusal is about, or its boxes would be dropped
    // unseen at the next save. Conditions typed with "by hand" are refused at the choice.
    function showLoaded() {
        showChosen();
        if (items.querySelector('.errorlist')) showPart(items, true);
        if (
            conditions.querySelector('.errorlist') ||
            document.querySelector('.field-filling .errorlist')
        ) {
            showPart(conditions, true);
        }
    }

    for (const choice of choices) choice.addEventListener('change', showChosen);
    window.addEventListener('pageshow', showLoaded);
    showLoaded();
});
