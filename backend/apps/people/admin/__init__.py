"""People admin (PRIVATE-mode tool). Every write goes through the services: people's own
for its records, vault's for sensitivity and the trash (hard rule 4).

A package, split by topic; importing it registers every admin class.
"""

from apps.people.admin import accounts, credits, decisions, people

__all__ = ["accounts", "credits", "decisions", "people"]
