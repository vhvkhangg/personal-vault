"""Insert the same starting categories and revisions on both machines."""

from typing import Any
from uuid import UUID

from django.db import migrations
from django.db.models import Q

from shared.ids import SEED_REV
from shared.text import normalize_name

SEED = (
    ('01a26cdb-d37f-7551-a269-f33a2b7be60b', 'expense', 'Ăn uống'),
    ('01a26cdb-d37f-7551-a269-f33bf210fcc3', 'expense', 'Đi lại'),
    ('01a26cdb-d37f-7551-a269-f33c53db5986', 'expense', 'Nhà ở'),
    ('01a26cdb-d37f-7551-a269-f33d56aa1c0a', 'expense', 'Hóa đơn'),
    ('01a26cdb-d37f-7551-a269-f33e4c2de81c', 'expense', 'Mua sắm'),
    ('01a26cdb-d37f-7551-a269-f33f182585b8', 'expense', 'Giải trí'),
    ('01a26cdb-d37f-7551-a269-f3402f522073', 'expense', 'Sức khỏe'),
    ('01a26cdb-d37f-7551-a269-f341b7bdedd6', 'expense', 'Giáo dục'),
    ('01a26cdb-d37f-7551-a269-f3424863bf79', 'expense', 'Quà tặng'),
    ('01a26cdb-d37f-7551-a269-f343e1055f10', 'expense', 'Khác'),
    ('01a26cdb-d37f-7551-a269-f344da714319', 'income', 'Lương'),
    ('01a26cdb-d37f-7551-a269-f34527fb50a6', 'income', 'Thưởng'),
    ('01a26cdb-d37f-7551-a269-f346eae22646', 'income', 'Lãi'),
    ('01a26cdb-d37f-7551-a269-f347c08fc3b1', 'income', 'Được cho'),
    ('01a26cdb-d37f-7551-a269-f3486e85121d', 'income', 'Khác'),
)


def seed(apps: Any, schema_editor: Any) -> None:
    rows = apps.get_model('finance', 'Category').objects.using(schema_editor.connection.alias)
    for category_id, flow, name in SEED:
        pk = UUID(category_id)
        normalized = normalize_name(name)
        if rows.filter(Q(pk=pk) | Q(flow=flow, normalized=normalized, parent__isnull=True)).exists():
            continue
        rows.create(pk=pk, flow=flow, name=name, normalized=normalized, seeded=True, rev=SEED_REV)


class Migration(migrations.Migration):
    dependencies = [('finance', '0001_initial')]

    # Owners can edit and move the seeded rows. Only reversing the table removes them.
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
