"""Allowlist validation for Cosmos field names that get interpolated
directly into SQL query text.

Cosmos SQL has no way to parameterize a property/column name - only
VALUES can be parameters (`@projectCodes` etc - see
cosmos_projects.py). Field names like COSMOS_PROJECT_CODE_FIELD are
operator-controlled config (.env), not end-user input, so this isn't
defending against a malicious caller - it's defending against a typo'd
or copy-pasted env var accidentally breaking out of the `c.<field>`
interpolation (a stray quote, space, or SQL keyword) and turning a
config mistake into a query-shape bug or, worse, a working-but-wrong
query that silently returns the wrong data.

The allowlist is a CHARACTER-CLASS allowlist (valid identifier
characters only), not a fixed list of specific literal field names.
Hardcoding one exact list of "the 4 field names we started with" would
defeat the entire point of making these configurable - if
salesPerson turns out to actually be called salesRep in production,
the fix has to be an env var change, not a code change (see
Verification Items Before Coding in the implementation plan and the
README's "Field-name assumptions").
"""
import re

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")


class InvalidFieldNameError(ValueError):
    """Raised when a configured Cosmos field name fails the identifier
    allowlist - always a configuration problem, never a request-time
    one (these values only ever come from settings, not request bodies)."""


def validate_field_name(name: str, setting_name: str) -> str:
    """Returns `name` unchanged if it's safe to interpolate into
    `c.<name>` in a Cosmos SQL query; raises InvalidFieldNameError
    otherwise. Call this on every configured field name before it
    touches a query string - see cosmos_projects.py."""
    if not name or not _IDENTIFIER_RE.match(name):
        raise InvalidFieldNameError(
            f"{setting_name}={name!r} is not a valid Cosmos field name (must match "
            f"{_IDENTIFIER_RE.pattern!r} - letters, digits, underscore, starting with a "
            f"letter or underscore, max 100 chars). Refusing to build a query with it."
        )
    return name
