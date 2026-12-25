import re
from datetime import datetime
from urllib.parse import urljoin

import httpx
import json5

from interview_harvest.models import CatalogEntry

SOURCE_NAME = "krasavchik"
MAP_URL = "https://map.krasavchik.club/"

_SCRIPT_PATH = re.compile(r"/_next/static/chunks/[A-Za-z0-9_.-]+\.js")
_CATALOG_START = re.compile(r'\[\{id:"[0-9a-f-]{36}",title:')
_MAP_DATE_FORMAT = "%b %d, %Y"


class CatalogNotFound(Exception):
    pass


def script_urls(page_html: str, base_url: str) -> list[str]:
    paths = dict.fromkeys(_SCRIPT_PATH.findall(page_html))
    return [urljoin(base_url, path) for path in paths]


def catalog_literal(script: str) -> str | None:
    start = _CATALOG_START.search(script)
    if start is None:
        return None
    depth = 0
    quote = None
    escaped = False
    for position in range(start.start(), len(script)):
        char = script[position]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'`":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return script[start.start() : position + 1]
    raise CatalogNotFound("catalog array is not closed")


def parse_catalog(literal: str) -> list[CatalogEntry]:
    return [
        CatalogEntry(
            source=SOURCE_NAME,
            external_id=item["id"],
            title=item["title"],
            published_on=datetime.strptime(item["date"], _MAP_DATE_FORMAT).date(),
            tags=tuple(item["tags"]),
            url=item["href"],
            access_level=item["subscriptionLevel"],
        )
        for item in json5.loads(literal)
    ]


def load_catalog(http: httpx.Client, map_url: str = MAP_URL) -> list[CatalogEntry]:
    page = http.get(map_url)
    page.raise_for_status()
    for url in script_urls(page.text, map_url):
        script = http.get(url)
        script.raise_for_status()
        literal = catalog_literal(script.text)
        if literal is not None:
            return parse_catalog(literal)
    raise CatalogNotFound(f"no script of {map_url} holds the catalog")
