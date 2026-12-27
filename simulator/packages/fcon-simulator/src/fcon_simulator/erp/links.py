"""How ERP 1 writes a key inside an entity's link (`__metadata.uri`): one rule for every link it serves.

odata.py writes its entities' and items' links with it, related.py its related records'; a link
read back is decoded by the server before odata.key_in_path reads it (simulator-fixes, issue 144
item 3).
"""

from urllib.parse import quote


def link_literal(key: str) -> str:
    """A key as a link writes it in a path: quoted, a quote in it doubled, then percent-encoded inside the quotes.

    So a key holding `#`, `%`, `?` or a space leads back to its entity; the server decodes the path
    before key_in_path reads it, so nothing more is decoded there.
    """
    return "'" + quote(key.replace("'", "''"), safe="") + "'"
