"""Společná normalizace Item pro porovnávání hodnot Oracle BOM."""

import re

_ITEM_PREFIX = re.compile(r"^[\s-]+")


def normalize_item(item: str) -> str:
    """Odebere pouze počáteční bílé znaky a pomlčky."""
    return _ITEM_PREFIX.sub("", item)
