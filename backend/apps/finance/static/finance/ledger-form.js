document.addEventListener('DOMContentLoaded', () => {
    const flow = document.getElementById('id_flow');
    const category = document.getElementById('id_category');
    const wallet = document.getElementById('id_to_wallet');
    const amount = document.getElementById('id_to_amount');
    if (!flow || !category || !wallet) return;

    function showField(field, shown) {
        const row = field.closest('.form-row');
        if (row) row.hidden = !shown;
        if (!shown) field.value = '';
    }

    function showFields() {
        const transfer = flow.value === 'transfer';
        showField(category, !transfer);
        showField(wallet, transfer);
        if (amount) showField(amount, transfer);
        for (const option of category.options) {
            if (!option.dataset.flow) continue;
            const allowed = option.dataset.flow === flow.value;
            option.hidden = !allowed;
            option.disabled = !allowed;
            if (!allowed && option.selected) category.value = '';
        }
    }

    flow.addEventListener('change', showFields);
    showFields();
});
