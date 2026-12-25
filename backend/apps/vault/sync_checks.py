"""The rules of tags on a version the owner mixed in a conflict (`record_checks.register_edit`)."""

from apps.vault import selectors, services
from apps.vault.models import Entry, EntryTag, TagGroup
from apps.vault.record_checks import Edit


def check_edited_entry(edit: Edit[Entry]) -> None:
    links = [link for link in edit.children.get(EntryTag, ()) if isinstance(link, EntryTag)]
    services.check_new_tags(edit.row.pk, {link.tag_id for link in links}, mode=edit.mode)


def check_edited_group(edit: Edit[TagGroup]) -> None:
    group = selectors.get_tag_group(edit.row.pk, mode=edit.mode)
    services.check_single_choice(group, single_choice=edit.row.single_choice, mode=edit.mode)
