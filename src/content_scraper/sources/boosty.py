import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx

from content_scraper.models import CatalogEntry, FetchedPost

API_ROOT = "https://api.boosty.to/v1"
MEDIA_BLOCK_TYPES = frozenset({"ok_video", "audio_file", "file"})
PARAGRAPH_END = "BLOCK_END"
HEADER_MARKS = {"header-one": "# ", "header-two": "## ", "header-three": "### "}
LIST_MARKS = {"unordered": lambda number: "- ", "ordered": lambda number: f"{number}. "}
LIST_INDENT = "  "
BLOCK_TYPES_KEPT_SINCE_SECOND_FORMAT = frozenset({"image", "video", "header", "list"})
LINK_EXPIRY_PARAMETER = "expire_time"
LINK_MARGIN = timedelta(hours=1)
REJECTED_TOKEN_STATUSES = frozenset({401, 403})


class TokenRejected(Exception):
    pass


def _inline_text(content: str) -> str:
    if content == "":
        return ""
    return json.loads(content)[0]


def _link_text(block: dict) -> str:
    label = _inline_text(block["content"])
    url = block["url"]
    return url if label == url else f"[{label}]({url})"


def _item_lines(items: list[dict], style: str, depth: int) -> list[str]:
    lines = []
    for number, item in enumerate(items, start=1):
        pieces = []
        for block in item["data"]:
            if block["type"] == "text":
                pieces.append(_inline_text(block["content"]))
            elif block["type"] == "link":
                pieces.append(_link_text(block))
            else:
                raise KeyError(f"list item holds a block of type {block['type']!r}")
        lines.append(LIST_INDENT * depth + LIST_MARKS[style](number) + "".join(pieces).strip())
        lines.extend(_item_lines(item["items"], style, depth + 1))
    return lines


def render_post(payload: dict) -> FetchedPost:
    paragraphs: list[str] = []
    current: list[str] = []
    media: list[dict] = []
    images: list[dict] = []
    external_videos: list[str] = []
    skipped: dict[str, None] = {}
    last_is_list = False

    def close_paragraph() -> None:
        nonlocal last_is_list
        text = "".join(current).strip()
        current.clear()
        if text:
            paragraphs.append(text)
            last_is_list = False

    for block in payload["data"]:
        kind = block["type"]
        if kind == "text":
            if block["modificator"] == PARAGRAPH_END:
                close_paragraph()
            else:
                current.append(_inline_text(block["content"]))
        elif kind == "header":
            text, style, _ = json.loads(block["content"])
            current.append(HEADER_MARKS[style] + text)
        elif kind == "link":
            current.append(_link_text(block))
        elif kind == "list":
            close_paragraph()
            lines = "\n".join(_item_lines(block["items"], block["style"], 0))
            if last_is_list:
                paragraphs[-1] += "\n" + lines
            else:
                paragraphs.append(lines)
            last_is_list = True
        elif kind == "image":
            images.append(block)
        elif kind == "video":
            external_videos.append(block["url"])
        elif kind in MEDIA_BLOCK_TYPES:
            media.append(block)
        else:
            skipped[kind] = None
    close_paragraph()
    return FetchedPost(
        external_id=payload["id"],
        title=payload["title"],
        has_access=payload["hasAccess"],
        text="\n\n".join(paragraphs),
        media=tuple(media),
        signed_query=payload["signedQuery"],
        skipped_block_types=tuple(skipped),
        images=tuple(images),
        external_videos=tuple(external_videos),
    )


def links_valid(post: FetchedPost, now: datetime) -> bool:
    if BLOCK_TYPES_KEPT_SINCE_SECOND_FORMAT.intersection(post.skipped_block_types):
        return False
    expires = datetime.fromtimestamp(int(parse_qs(post.signed_query.lstrip("?"))[LINK_EXPIRY_PARAMETER][0]), UTC)
    return now + LINK_MARGIN < expires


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
        self._token_accepted = access_token is None

    def post(self, post_id: str) -> FetchedPost:
        return render_post(self._payload(post_id))

    def describe(self, post_id: str, source: str, url: str) -> CatalogEntry:
        return describe_post(self._payload(post_id), source, url)

    def _payload(self, post_id: str) -> dict:
        self._check_token()
        response = self._http.get(f"{API_ROOT}/blog/{self._blog}/post/{post_id}", headers=self._headers)
        if self._headers and response.status_code in REJECTED_TOKEN_STATUSES:
            raise _rejected(response.status_code)
        response.raise_for_status()
        return response.json()

    def _check_token(self) -> None:
        if self._token_accepted:
            return
        response = self._http.get(f"{API_ROOT}/user/current", headers=self._headers)
        if response.status_code in REJECTED_TOKEN_STATUSES:
            raise _rejected(response.status_code)
        response.raise_for_status()
        self._token_accepted = True


def _rejected(status: int) -> TokenRejected:
    return TokenRejected(
        f"Boosty answered {status} to the access token: it expired or was revoked. "
        "Sign in to boosty.to again and put the fresh `auth` cookie into BOOSTY_AUTH_COOKIE; no post was marked as closed"
    )
