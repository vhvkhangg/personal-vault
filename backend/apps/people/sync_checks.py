"""Rules on a person version the owner mixed in a conflict or took back."""

from apps.people import services
from apps.people.models import Person, PersonRelationship
from apps.vault.record_checks import Edit


def check_edited_person(edit: Edit[Person]) -> None:
    """Refuse a mixed or taken-back "Chính tôi" with any relationship, note or tick."""
    person = edit.row
    rows = [
        row
        for row in edit.children.get(PersonRelationship, ())
        if isinstance(row, PersonRelationship)
    ]
    services.check_me_relationships(
        role=person.role,
        relationships=[row.kind for row in rows],
        relationship_note=person.relationship_note,
        lost_contact=person.lost_contact,
    )
