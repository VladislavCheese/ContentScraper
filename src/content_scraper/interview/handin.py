import base64
import html
import re
import subprocess
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

from content_scraper.interview.taskrecords import HandedFile
from content_scraper.tasks.checks import BUILD_TIMEOUT_SECONDS, build_check, safe_relative
from content_scraper.tasks.contract import Build, BuildCheck, CodeFile, CodingTask

GO = "go"
GO_SUFFIX = ".go"
SOLUTION_FILES = {"go": "solution.go", "sql": "solution.sql"}
DRAWING_SUFFIX = ".drawio"
TEXT_SUFFIXES = frozenset({".mmd", ".mermaid", ".md", ".txt", ""})
MAX_FILE_CHARS = 60_000
MAX_FILES = 40
TAG = re.compile(r"<[^>]+>")


class NotReadable(Exception):
    pass


@dataclass(frozen=True)
class _Source:
    path: str
    language: str
    content: str


def _with_newline(content: str) -> str:
    return content if content.endswith("\n") else f"{content}\n"


def lay_out(workspace: Path, task: CodingTask) -> list[Path]:
    workspace.mkdir(parents=True, exist_ok=True)
    written = []
    for code in task.starter:
        target = workspace / safe_relative(code.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_with_newline(code.content), encoding="utf-8")
        written.append(target)
    if not written:
        name = SOLUTION_FILES.get(task.programming_language.casefold(), "solution.txt")
        (workspace / name).write_text("", encoding="utf-8")
        written.append(workspace / name)
    return written


def collected(workspace: Path) -> tuple[HandedFile, ...]:
    paths = sorted(path for path in workspace.rglob("*") if path.is_file())
    if len(paths) > MAX_FILES:
        raise NotReadable(f"в рабочей папке больше {MAX_FILES} файлов")
    return tuple(handed(str(path.relative_to(workspace)), path.read_bytes()) for path in paths)


def handed(name: str, content: bytes) -> HandedFile:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise NotReadable(f"{name} — не текстовый файл") from error
    if len(text) > MAX_FILE_CHARS:
        raise NotReadable(f"{name} длиннее {MAX_FILE_CHARS} знаков")
    return HandedFile(path=name, content=text)


def changed(files: Sequence[HandedFile], starter: Sequence[CodeFile]) -> tuple[HandedFile, ...]:
    given = {str(safe_relative(code.path)): _with_newline(code.content) for code in starter}
    return tuple(file for file in files if file.content.strip() and given.get(file.path) != _with_newline(file.content))


def build_of(files: Sequence[HandedFile], task: CodingTask) -> BuildCheck | None:
    if task.programming_language.casefold() != GO:
        return None
    whole_starter = {str(safe_relative(code.path)) for code in task.starter if "package " in code.content}
    new = {file.path for file in changed(files, task.starter)}
    sources = [_Source(file.path, GO, file.content) for file in files if file.path.endswith(GO_SUFFIX) and (file.path in new or file.path in whole_starter)]
    if not sources:
        return None
    try:
        return build_check(sources)
    except subprocess.TimeoutExpired:
        return BuildCheck(state=Build.FAILS, tool="go build", output=f"the build did not finish in {BUILD_TIMEOUT_SECONDS} seconds")


def _plain(value: str | None) -> str:
    return " ".join(html.unescape(TAG.sub(" ", value or "")).split())


def _graph(diagram: ElementTree.Element) -> ElementTree.Element:
    model = diagram.find("mxGraphModel")
    if model is not None:
        return model
    packed = (diagram.text or "").strip()
    if not packed:
        raise NotReadable("в файле draw.io есть пустая страница")
    return ElementTree.fromstring(unquote(zlib.decompress(base64.b64decode(packed), -15).decode("utf-8")))


def _page_text(diagram: ElementTree.Element) -> list[str]:
    cells = list(_graph(diagram).iter("mxCell"))
    edges = {cell.get("id"): cell for cell in cells if cell.get("edge") == "1"}
    labels = {cell.get("id"): _plain(cell.get("value")) for cell in cells if cell.get("vertex") == "1" and cell.get("parent") not in edges}
    edge_labels = {cell.get("parent"): _plain(cell.get("value")) for cell in cells if cell.get("vertex") == "1" and cell.get("parent") in edges}
    lines = [f"Page: {diagram.get('name') or 'unnamed'}"]
    lines += [f"- {label}" for label in labels.values() if label]
    for edge_id, edge in edges.items():
        label = _plain(edge.get("value")) or edge_labels.get(edge_id, "")
        ends = f"{labels.get(edge.get('source'), '?')} -> {labels.get(edge.get('target'), '?')}"
        lines.append(f"- {ends}: {label}" if label else f"- {ends}")
    return lines


def drawing_as_text(content: str) -> str:
    try:
        root = ElementTree.fromstring(content)
        pages = [root] if root.tag == "mxGraphModel" else list(root.iter("diagram"))
        if not pages:
            raise NotReadable("в файле draw.io нет страниц")
        return "\n".join(line for page in pages for line in (_page_text(page) if page.tag == "diagram" else _page_text(_wrapped(page))))
    except (ElementTree.ParseError, zlib.error, ValueError) as error:
        raise NotReadable(f"файл draw.io не читается: {error}") from error


def _wrapped(model: ElementTree.Element) -> ElementTree.Element:
    diagram = ElementTree.Element("diagram", {"name": "unnamed"})
    diagram.append(model)
    return diagram


def diagram_as_text(file: HandedFile) -> str:
    suffix = Path(file.path).suffix.casefold()
    if suffix == DRAWING_SUFFIX:
        return drawing_as_text(file.content)
    if suffix in TEXT_SUFFIXES:
        return file.content.strip()
    raise NotReadable(f"схему читаю как текст: .drawio, Mermaid (.mmd) или описание словами, а не {suffix}")
