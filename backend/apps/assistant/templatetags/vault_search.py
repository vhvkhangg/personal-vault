from django import template

from apps.assistant.selectors import scope_options

register = template.Library()
register.simple_tag(scope_options, name="vault_search_scopes")
