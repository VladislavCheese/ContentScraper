import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

import httpx
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from content_scraper.media import is_attachment, title_suffix
from content_scraper.models import FetchedPost

INDEX_VERSION = 1
IMAGE_SUFFIXES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
SAFE_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")
MAX_ATTACHMENT_BYTES = 200_000_000
MAX_TEXT_CHARS = 2_000_000
MAX_PDF_PAGES = 400
MAX_ARCHIVE_MEMBERS = 5_000
MAX_ARCHIVE_TEXT_FILES = 300
MAX_ARCHIVE_MEMBER_BYTES = 300_000
ZIP_ENCRYPTED_FLAG = 0x1
PLAIN_TEXT_SUFFIXES = frozenset({".txt", ".md"})
HTML_SUFFIXES = frozenset({".html", ".htm"})
SOURCE_SUFFIXES = frozenset(
    ".go .mod .java .kt .kts .py .js .ts .tsx .jsx .sql .sh .rb .rs .c .h .cpp .cs .php .scala .swift .proto .graphql "
    ".md .txt .yaml .yml .json .toml .xml .gradle .properties .env.example .cfg .ini .html .css .tf".split()
)
SOURCE_NAMES = frozenset({"dockerfile", "makefile", "readme", "license"})
HTML_TAGS_WITHOUT_TEXT = frozenset({"script", "style", "head"})
HTML_TAGS_THAT_BREAK_A_LINE = frozenset({"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "section"})


class AssetError(Exception):
    pass


class AssetDownloadFailed(AssetError):
    def __init__(self, asset_id: str, status: int):
        super().__init__(f"asset {asset_id}: HTTP {status}")
        self.status = status


class _Unreadable(Exception):
    pass


class _HtmlText(HTMLParser):
    def __init__(self):
        super().__init__()
        self._muted = 0
        self.pieces: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in HTML_TAGS_WITHOUT_TEXT:
            self._muted += 1
        elif tag in HTML_TAGS_THAT_BREAK_A_LINE:
            self.pieces.append("\n")

    def handle_endtag(self, tag):
        if tag in HTML_TAGS_WITHOUT_TEXT and self._muted:
            self._muted -= 1

    def handle_data(self, data):
        if not self._muted:
            self.pieces.append(data)


def _decoded(content: bytes) -> str:
    if b"\x00" in content:
        raise _Unreadable("binary content")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise _Unreadable("not UTF-8 text") from error


def html_text(content: bytes) -> str:
    parser = _HtmlText()
    parser.feed(_decoded(content))
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.pieces).splitlines())
    return "\n".join(line for line in lines if line)


def pdf_text(path: Path) -> str:
    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            raise _Unreadable("the pdf is encrypted")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise _Unreadable(f"more than {MAX_PDF_PAGES} pages")
        pages = [page.extract_text() for page in reader.pages]
    except PyPdfError as error:
        raise _Unreadable(f"the pdf cannot be read: {type(error).__name__}") from error
    return "\n\n".join(page.strip() for page in pages if page.strip())


def _is_source_file(name: PurePosixPath) -> bool:
    return name.suffix.lower() in SOURCE_SUFFIXES or name.name.lower() in SOURCE_NAMES


def archive_text(path: Path) -> str:
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as error:
        raise _Unreadable("not a zip archive") from error
    with archive:
        members = archive.infolist()
        if len(members) > MAX_ARCHIVE_MEMBERS:
            raise _Unreadable(f"more than {MAX_ARCHIVE_MEMBERS} files inside")
        sections = []
        total = 0
        for member in members:
            name = PurePosixPath(member.filename)
            if member.is_dir() or not _is_source_file(name) or member.file_size > MAX_ARCHIVE_MEMBER_BYTES:
                continue
            if member.flag_bits & ZIP_ENCRYPTED_FLAG:
                continue
            if len(sections) == MAX_ARCHIVE_TEXT_FILES:
                break
            try:
                with archive.open(member) as packed:
                    content = packed.read(MAX_ARCHIVE_MEMBER_BYTES + 1)
            except zipfile.BadZipFile as error:
                raise _Unreadable("the zip archive is damaged") from error
            if len(content) > MAX_ARCHIVE_MEMBER_BYTES:
                continue
            try:
                text = _decoded(content)
            except _Unreadable:
                continue
            total += len(text)
            if total > MAX_TEXT_CHARS:
                break
            sections.append(f"=== {member.filename} ===\n{text.strip()}")
    return "\n\n".join(sections)


def _extracted(path: Path, suffix: str) -> str:
    if suffix == ".pdf":
        text = pdf_text(path)
    elif suffix in PLAIN_TEXT_SUFFIXES:
        text = _decoded(path.read_bytes())
    elif suffix in HTML_SUFFIXES:
        text = html_text(path.read_bytes())
    elif suffix == ".zip":
        text = archive_text(path)
    else:
        raise _Unreadable(f"no text extraction for {suffix or 'a file without an extension'}")
    if not text.strip():
        raise _Unreadable("no text inside")
    return text[:MAX_TEXT_CHARS]


class AssetCollector:
    def __init__(self, http: httpx.Client, media_dir: Path, attachments_dir: Path):
        self._http = http
        self._media_dir = media_dir
        self._attachments_dir = attachments_dir

    def collect(self, post: FetchedPost) -> dict:
        images = [self._image(block, self._media_dir / post.external_id) for block in post.images]
        directory = self._attachments_dir / post.external_id
        attachments = [
            self._attachment(block, post.signed_query, directory) for block in post.media if is_attachment(block)
        ]
        return {"version": INDEX_VERSION, "post_id": post.external_id, "images": images, "attachments": attachments}

    def _image(self, block: dict, directory: Path) -> dict:
        kept = sorted(directory.glob(f"{block['id']}.*")) if directory.exists() else []
        kept = [path for path in kept if path.suffix in IMAGE_SUFFIXES.values()]
        if kept:
            return {"id": block["id"], "file": kept[0].name, "bytes": kept[0].stat().st_size}
        response = self._http.get(block["url"])
        if response.status_code != httpx.codes.OK:
            raise AssetDownloadFailed(block["id"], response.status_code)
        content_type = response.headers["content-type"].split(";")[0].strip()
        if content_type not in IMAGE_SUFFIXES:
            raise AssetError(f"image {block['id']} came as {content_type}")
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{block['id']}{IMAGE_SUFFIXES[content_type]}"
        partial = target.with_name(f"{target.name}.part")
        partial.write_bytes(response.content)
        partial.replace(target)
        return {"id": block["id"], "file": target.name, "bytes": len(response.content)}

    def _attachment(self, block: dict, signed_query: str, directory: Path) -> dict:
        suffix = title_suffix(block)
        entry = {
            "id": block["id"],
            "name": block["title"],
            "type": suffix.lstrip("."),
            "bytes": block["size"],
            "file": None,
            "text_file": None,
            "skipped": None,
        }
        if block["size"] > MAX_ATTACHMENT_BYTES:
            return {**entry, "skipped": f"larger than {MAX_ATTACHMENT_BYTES} bytes, not downloaded"}
        target = directory / f"{block['id']}{suffix if SAFE_SUFFIX.fullmatch(suffix) else ''}"
        if not target.exists():
            self._download(block["id"], block["url"] + signed_query, target)
        entry = {**entry, "file": target.name, "bytes": target.stat().st_size}
        try:
            text = _extracted(target, suffix)
        except _Unreadable as reason:
            return {**entry, "skipped": str(reason)}
        text_file = directory / f"{block['id']}.extracted.txt"
        text_file.write_text(text, encoding="utf-8")
        return {**entry, "text_file": text_file.name}

    def _download(self, asset_id: str, url: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.part")
        with self._http.stream("GET", url) as response:
            if response.status_code != httpx.codes.OK:
                raise AssetDownloadFailed(asset_id, response.status_code)
            received = 0
            with partial.open("wb") as sink:
                for chunk in response.iter_bytes():
                    received += len(chunk)
                    if received > MAX_ATTACHMENT_BYTES:
                        sink.close()
                        partial.unlink()
                        raise AssetError(f"attachment {asset_id} is larger than {MAX_ATTACHMENT_BYTES} bytes")
                    sink.write(chunk)
        partial.replace(target)
