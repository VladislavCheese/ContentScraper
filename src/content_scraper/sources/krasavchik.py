import re
from datetime import datetime

import httpx

from content_scraper.models import CatalogEntry, FetchedPost
from content_scraper.sources.boosty import BoostyBlog, links_valid
from content_scraper.sources.krasavchik_map import SOURCE_NAME, load_catalog

BLOG = "itkrasavchik"
_POST_URL = re.compile(rf"^https://boosty\.to/{BLOG}/posts/(?P<id>[0-9a-f-]{{36}})(?:[/?#].*)?$")


class UnknownPost(Exception):
    pass


def post_id_from_url(url: str) -> str:
    match = _POST_URL.match(url)
    if match is None:
        raise UnknownPost(f"{url} is not a post of boosty.to/{BLOG}")
    return match.group("id")


class Krasavchik:
    name = SOURCE_NAME

    def __init__(self, http: httpx.Client, access_token: str | None):
        self._http = http
        self._blog = BoostyBlog(http, BLOG, access_token)

    def catalog(self) -> list[CatalogEntry]:
        return load_catalog(self._http)

    def entry_for_url(self, url: str) -> CatalogEntry:
        post_id = post_id_from_url(url)
        for entry in self.catalog():
            if entry.external_id == post_id:
                return entry
        return self._blog.describe(post_id, self.name, f"https://boosty.to/{BLOG}/posts/{post_id}")

    def fetch(self, entry: CatalogEntry) -> FetchedPost:
        return self._blog.post(entry.external_id)

    def current(self, post: FetchedPost, now: datetime) -> bool:
        return links_valid(post, now)
