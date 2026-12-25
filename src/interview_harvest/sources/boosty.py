import json
from datetime import UTC, datetime

import httpx

from interview_harvest.models import CatalogEntry, FetchedPost

API_ROOT = "https://api.boosty.to/v1"
MEDIA_BLOCK_TYPES = frozenset({"ok_video", "audio_file", "file"})
PARAGRAPH_END = "BLOCK_END"


def _inline_text(content: str) -> str:
    if content == "":
        return ""
    return json.loads(content)[0]


def render_post(payload: dict) -> FetchedPost:
    paragraphs: list[str] = []
    current: list[str] = []
    media: list[dict] = []
    skipped: dict[str, None] = {}
    for block in payload["data"]:
        kind = block["type"]
        if kind == "text":
            if block["modificator"] == PARAGRAPH_END:
                paragraphs.append("".join(current))
                current = []
            else:
                current.append(_inline_text(block["content"]))
        elif kind == "link":
            label = _inline_text(block["content"])
            url = block["url"]
            current.append(url if label == url else f"[{label}]({url})")
        elif kind in MEDIA_BLOCK_TYPES:
            media.append(block)
        else:
            skipped[kind] = None
    paragraphs.append("".join(current))
    return FetchedPost(
        external_id=payload["id"],
        title=payload["title"],
        has_access=payload["hasAccess"],
        text="\n\n".join(p.strip() for p in paragraphs if p.strip()),
        media=tuple(media),
        signed_query=payload["signedQuery"],
        skipped_block_types=tuple(skipped),
    )


def describe_post(payload: dict, source: str, url: str) -> CatalogEntry:
    return CatalogEntry(
        source=source,
        external_id=payload["id"],
        title=payload["title"],
        published_on=datetime.fromtimestamp(payload["publishTime"], UTC).date(),
        tags=tuple(tag["title"] for tag in payload["tags"]),
        url=url,
        access_level=payload["subscriptionLevel"]["name"],
    )


class BoostyBlog:
    def __init__(self, http: httpx.Client, blog: str, access_token: str | None):
        self._http = http
        self._blog = blog
        self._headers = {} if access_token is None else {"Authorization": f"Bearer {access_token}"}

    def post(self, post_id: str) -> FetchedPost:
        return render_post(self._payload(post_id))

    def describe(self, post_id: str, source: str, url: str) -> CatalogEntry:
        return describe_post(self._payload(post_id), source, url)

    def _payload(self, post_id: str) -> dict:
        response = self._http.get(f"{API_ROOT}/blog/{self._blog}/post/{post_id}", headers=self._headers)
        response.raise_for_status()
        return response.json()
