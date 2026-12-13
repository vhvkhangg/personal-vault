document.addEventListener('DOMContentLoaded', () => {
    const flow = document.getElementById('id_flow');
    const parent = document.getElementById('id_parent');
    if (!flow || !parent) return;

    function filterParents() {
        for (const option of parent.options) {
            if (!option.dataset.flow) continue;
            const allowed = option.dataset.flow === flow.value;
            option.hidden = !allowed;
            option.disabled = !allowed;
            if (!allowed && option.selected) parent.value = '';
        }
    }

    flow.addEventListener('change', filterParents);
    filterParents();
});
