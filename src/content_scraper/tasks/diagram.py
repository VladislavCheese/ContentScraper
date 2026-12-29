import html
import re
import textwrap
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from content_scraper.tasks.contract import Arrow, Diagram, NodeKind

HOST = "content-scraper"
PAGE_WIDTH = 1169
PAGE_HEIGHT = 827
MARGIN = 40
COLUMN_GAP = 110
ROW_GAP = 80
SAME_LINE = 0.05
GROUP_PADDING = 25
GROUP_HEADER = 30
NODE_HEIGHT = 60
MIN_NODE_WIDTH = 120
LABEL_CHAR_WIDTH = 8
LABEL_LINE_CHARS = 22
LABEL_LINE_HEIGHT = 18
NODE_PADDING = 30
WIDE_PADDING = 80
TEXT_WIDTH = 760
TEXT_LINE_HEIGHT = 20
TEXT_LINE_CHARS = 95
TEXT_GAP = 20
NOTE_WIDTH = 300

NODE_STYLES = {
    NodeKind.SERVICE: "rounded=1;whiteSpace=wrap;html=1;fillColor=#DAE8FC;strokeColor=#6C8EBF;",
    NodeKind.DATABASE: "shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=15;fillColor=#E1D5E7;strokeColor=#9673A6;",
    NodeKind.STORAGE: "shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=15;fillColor=#F5F5F5;strokeColor=#666666;",
    NodeKind.QUEUE: "shape=cylinder3;direction=south;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=15;fillColor=#FFE6CC;strokeColor=#D79B00;",
    NodeKind.CACHE: "shape=hexagon;perimeter=hexagonPerimeter2;whiteSpace=wrap;html=1;fixedSize=1;fillColor=#FFF2CC;strokeColor=#D6B656;",
    NodeKind.CLIENT: "rounded=1;arcSize=50;whiteSpace=wrap;html=1;fillColor=#D5E8D4;strokeColor=#82B366;",
    NodeKind.EXTERNAL: "ellipse;shape=cloud;perimeter=cloudPerimeter;whiteSpace=wrap;html=1;fillColor=#F5F5F5;strokeColor=#666666;",
    NodeKind.BALANCER: "rhombus;whiteSpace=wrap;html=1;fillColor=#DAE8FC;strokeColor=#6C8EBF;",
    NodeKind.WORKER: "ellipse;whiteSpace=wrap;html=1;fillColor=#DAE8FC;strokeColor=#6C8EBF;",
    NodeKind.NOTE: "shape=note;whiteSpace=wrap;html=1;backgroundOutline=1;size=14;fillColor=#FFF9DB;strokeColor=#D6B656;",
    NodeKind.OTHER: "rounded=0;whiteSpace=wrap;html=1;",
}
TALL_KINDS = frozenset({NodeKind.DATABASE, NodeKind.STORAGE, NodeKind.EXTERNAL, NodeKind.BALANCER})
WIDE_KINDS = frozenset({NodeKind.EXTERNAL, NodeKind.BALANCER, NodeKind.CACHE})
NOT_ON_THE_BOARD = "(на доске без подписи)"
UNNAMED_FRAME = "зона"
UNNAMED_SHAPES = {
    NodeKind.SERVICE: "сервис",
    NodeKind.DATABASE: "база данных",
    NodeKind.STORAGE: "хранилище",
    NodeKind.QUEUE: "очередь",
    NodeKind.CACHE: "кеш",
    NodeKind.CLIENT: "клиент",
    NodeKind.EXTERNAL: "внешняя система",
    NodeKind.BALANCER: "балансировщик",
    NodeKind.WORKER: "воркер",
    NodeKind.NOTE: "заметка",
    NodeKind.OTHER: "элемент",
}
EDGE_STYLE = "html=1;rounded=0;labelBackgroundColor=#FFFFFF;"
ARROW_STYLES = {
    Arrow.FORWARD: "endArrow=classic;",
    Arrow.BOTH: "endArrow=classic;startArrow=classic;",
    Arrow.NONE: "endArrow=none;",
}
GROUP_STYLE = "swimlane;startSize=30;html=1;fillColor=#F7F8FA;strokeColor=#D5DAE1;"
TEXT_STYLE = "text;html=1;whiteSpace=wrap;align=left;verticalAlign=top;spacing=8;fontSize=13;strokeColor=#D5DAE1;fillColor=#FFFFFF;"
CODE_STYLE = "text;html=1;whiteSpace=wrap;align=left;verticalAlign=top;spacing=8;fontSize=12;fontFamily=Courier New;strokeColor=#D5DAE1;fillColor=#F7F8FA;"

MERMAID_SHAPES = {
    NodeKind.DATABASE: ('[("', '")]'),
    NodeKind.STORAGE: ('[("', '")]'),
    NodeKind.QUEUE: ('[["', '"]]'),
    NodeKind.CACHE: ('{{"', '"}}'),
    NodeKind.CLIENT: ('(["', '"])'),
    NodeKind.EXTERNAL: ('(("', '"))'),
    NodeKind.BALANCER: ('{"', '"}'),
    NodeKind.WORKER: ('("', '")'),
}
MERMAID_PLAIN = ('["', '"]')
MERMAID_ARROWS = {Arrow.FORWARD: "-->", Arrow.BOTH: "<-->", Arrow.NONE: "---"}
MERMAID_ESCAPES = (("&", "#amp;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"))
MERMAID_BREAK = "<br/>"
MERMAID_FRAME = re.compile(r'^subgraph (g\d+)\["(.*)"\]$')
MERMAID_SHAPE = re.compile(r'^(n\d+|note\d+)[\[({]+"(.*)"[\])}]+$')
MERMAID_LINK = re.compile(r'^(n\d+) (-->|<-->|---)(?:\|"(.*)"\|)? (n\d+)$')
DRAWN_BREAK = re.compile(r"<br\s*/?>")
DRAWN_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class TextBlock:
    title: str
    body: str
    code: bool


@dataclass(frozen=True)
class Page:
    name: str
    texts: tuple[TextBlock, ...]
    diagram: Diagram | None


@dataclass(frozen=True)
class Frame:
    id: str
    caption: str


@dataclass(frozen=True)
class Shape:
    id: str
    caption: str
    kind: NodeKind
    frame: str | None


@dataclass(frozen=True)
class Link:
    source: str
    target: str
    caption: str
    arrow: Arrow


@dataclass(frozen=True)
class Picture:
    frames: tuple[Frame, ...]
    shapes: tuple[Shape, ...]
    links: tuple[Link, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Content:
    frames: tuple[str, ...]
    shapes: tuple[tuple[str, str], ...]
    links: tuple[tuple[str, str, str, str], ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Layout:
    nodes: dict[str, Box]
    groups: dict[str, Box]
    width: int
    height: int


def picture_of(diagram: Diagram) -> Picture:
    populated = {node.group for node in diagram.nodes}
    frames: list[Frame] = []
    for group in diagram.groups:
        if group.id in populated:
            unnamed = sum(1 for frame in frames if frame.caption.endswith(NOT_ON_THE_BOARD)) + 1
            frames.append(Frame(group.id, group.label if group.label.strip() else f"{UNNAMED_FRAME} {unnamed} {NOT_ON_THE_BOARD}"))
    framed = {frame.id for frame in frames}
    unnamed_shapes: Counter[NodeKind] = Counter()
    shapes: list[Shape] = []
    for node in diagram.nodes:
        caption = node.label
        if not caption.strip():
            unnamed_shapes[node.kind] += 1
            caption = f"{UNNAMED_SHAPES[node.kind]} {unnamed_shapes[node.kind]} {NOT_ON_THE_BOARD}"
        shapes.append(Shape(node.id, caption, node.kind, node.group if node.group in framed else None))
    links = tuple(Link(edge.source, edge.target, edge.label, edge.arrow) for edge in diagram.edges)
    return Picture(tuple(frames), tuple(shapes), links, tuple(text for text in diagram.texts if text.strip()))


def content_of(picture: Picture) -> Content:
    frames = {frame.id: _plain(frame.caption) for frame in picture.frames}
    captions = {shape.id: _plain(shape.caption) for shape in picture.shapes}
    return Content(
        frames=tuple(sorted(frames.values())),
        shapes=tuple(sorted((captions[shape.id], frames[shape.frame] if shape.frame is not None else "") for shape in picture.shapes)),
        links=tuple(sorted((captions[link.source], captions[link.target], _plain(link.caption), str(link.arrow)) for link in picture.links)),
        notes=tuple(sorted(_plain(note) for note in picture.notes)),
    )


def content_differences(expected: Content, found: Content) -> list[str]:
    differences: list[str] = []
    for what, wanted, present in (
        ("frame", expected.frames, found.frames),
        ("shape", [_shape_name(shape) for shape in expected.shapes], [_shape_name(shape) for shape in found.shapes]),
        ("link", [_link_name(link) for link in expected.links], [_link_name(link) for link in found.links]),
        ("note", expected.notes, found.notes),
    ):
        lacking = Counter(wanted) - Counter(present)
        extra = Counter(present) - Counter(wanted)
        differences += [f"lacks the {what} {name}" for name in sorted(lacking.elements())]
        differences += [f"has the {what} {name}, which the diagram does not have" for name in sorted(extra.elements())]
    return differences


def _shape_name(shape: tuple[str, str]) -> str:
    return f"{shape[0]} in {shape[1]}" if shape[1] else shape[0]


def _link_name(link: tuple[str, str, str, str]) -> str:
    source, target, caption, arrow = link
    return f"{source} {MERMAID_ARROWS[Arrow(arrow)]} {target}" + (f" ({caption})" if caption else "")


def _plain(text: str) -> str:
    return " ".join(text.split())


def label_lines(label: str) -> list[str]:
    return [piece for line in label.splitlines() for piece in textwrap.wrap(line, LABEL_LINE_CHARS, break_long_words=False, break_on_hyphens=False) or [""]]


def node_size(label: str, kind: NodeKind) -> tuple[int, int]:
    lines = label_lines(label)
    longest = max((len(line) for line in lines), default=0)
    width = max(MIN_NODE_WIDTH, longest * LABEL_CHAR_WIDTH + (WIDE_PADDING if kind in WIDE_KINDS else NODE_PADDING))
    height = max(NODE_HEIGHT + (20 if kind in TALL_KINDS else 0), len(lines) * LABEL_LINE_HEIGHT + (50 if kind in WIDE_KINDS else 24))
    return width, height


def node_value(label: str) -> str:
    return "<br>".join(html.escape(line) for line in label_lines(label))


def ranks_of(positions: dict[str, float]) -> dict[str, int]:
    ranks: dict[str, int] = {}
    rank = -1
    last: float | None = None
    for item, position in sorted(positions.items(), key=lambda pair: pair[1]):
        if last is None or position - last > SAME_LINE:
            rank += 1
            last = position
        ranks[item] = rank
    return ranks


def cells_of(diagram: Diagram) -> dict[str, tuple[int, int]]:
    columns = ranks_of({node.id: node.x for node in diagram.nodes})
    rows = ranks_of({node.id: node.y for node in diagram.nodes})
    taken: set[tuple[int, int]] = set()
    cells: dict[str, tuple[int, int]] = {}
    for node in sorted(diagram.nodes, key=lambda item: (columns[item.id], item.y)):
        column, row = columns[node.id], rows[node.id]
        while (column, row) in taken:
            row += 1
        taken.add((column, row))
        cells[node.id] = (column, row)
    return cells


def laid_out(diagram: Diagram, top: int = MARGIN) -> Layout:
    cells = cells_of(diagram)
    sizes = {shape.id: node_size(shape.caption, shape.kind) for shape in picture_of(diagram).shapes}
    widths: dict[int, int] = {}
    heights: dict[int, int] = {}
    for node_id, (column, row) in cells.items():
        widths[column] = max(widths.get(column, 0), sizes[node_id][0])
        heights[row] = max(heights.get(row, 0), sizes[node_id][1])
    lefts = _offsets(widths, MARGIN + GROUP_PADDING, COLUMN_GAP)
    tops = _offsets(heights, top + GROUP_HEADER + GROUP_PADDING, ROW_GAP)
    absolute = {
        node_id: Box(lefts[column] + (widths[column] - sizes[node_id][0]) // 2, tops[row] + (heights[row] - sizes[node_id][1]) // 2, *sizes[node_id])
        for node_id, (column, row) in cells.items()
    }
    groups: dict[str, Box] = {}
    nodes = dict(absolute)
    for group in diagram.groups:
        members = [absolute[node.id] for node in diagram.nodes if node.group == group.id]
        if not members:
            continue
        left = min(box.x for box in members) - GROUP_PADDING
        upper = min(box.y for box in members) - GROUP_PADDING - GROUP_HEADER
        right = max(box.x + box.width for box in members) + GROUP_PADDING
        lower = max(box.y + box.height for box in members) + GROUP_PADDING
        groups[group.id] = Box(left, upper, right - left, lower - upper)
        for node in diagram.nodes:
            if node.group == group.id:
                box = absolute[node.id]
                nodes[node.id] = Box(box.x - left, box.y - upper, box.width, box.height)
    width = max(box.x + box.width for box in absolute.values()) + GROUP_PADDING + MARGIN
    height = max(box.y + box.height for box in absolute.values()) + GROUP_PADDING + MARGIN
    return Layout(nodes, groups, width, height)


def _offsets(sizes: dict[int, int], start: int, gap: int) -> dict[int, int]:
    offsets: dict[int, int] = {}
    position = start
    for index in sorted(sizes):
        offsets[index] = position
        position += sizes[index] + gap
    return offsets


def drawio(pages: Sequence[Page]) -> str:
    root = ET.Element("mxfile", {"host": HOST, "pages": str(len(pages))})
    for number, page in enumerate(pages, start=1):
        holder = ET.SubElement(root, "diagram", {"id": f"page-{number}", "name": page.name})
        model = ET.SubElement(
            holder,
            "mxGraphModel",
            {"grid": "1", "gridSize": "10", "page": "1", "pageWidth": str(PAGE_WIDTH), "pageHeight": str(PAGE_HEIGHT)},
        )
        cells = ET.SubElement(model, "root")
        ET.SubElement(cells, "mxCell", {"id": "0"})
        ET.SubElement(cells, "mxCell", {"id": "1", "parent": "0"})
        y = MARGIN
        for position, block in enumerate(page.texts, start=1):
            y = _text_cell(cells, f"text-{position}", block, MARGIN, y) + TEXT_GAP
        if page.diagram is not None:
            _diagram_cells(cells, page.diagram, y)
    ET.indent(root)
    return ET.tostring(root, encoding="unicode") + "\n"


def _text_cell(cells: ET.Element, cell_id: str, block: TextBlock, x: int, y: int) -> int:
    lines = sum(max(1, -(-len(line) // TEXT_LINE_CHARS)) for line in block.body.splitlines()) + 2
    height = lines * TEXT_LINE_HEIGHT + 16
    body = f"<pre>{html.escape(block.body)}</pre>" if block.code else html.escape(block.body).replace("\n", "<br>")
    cell = ET.SubElement(
        cells,
        "mxCell",
        {"id": cell_id, "value": f"<b>{html.escape(block.title)}</b><br>{body}", "style": CODE_STYLE if block.code else TEXT_STYLE, "vertex": "1", "parent": "1"},
    )
    _geometry(cell, Box(x, y, TEXT_WIDTH, height))
    return y + height


def _diagram_cells(cells: ET.Element, diagram: Diagram, top: int) -> None:
    layout = laid_out(diagram, top)
    picture = picture_of(diagram)
    for frame in picture.frames:
        cell = ET.SubElement(cells, "mxCell", {"id": f"g-{frame.id}", "value": html.escape(frame.caption), "style": GROUP_STYLE, "vertex": "1", "parent": "1"})
        _geometry(cell, layout.groups[frame.id])
    frames_of = {shape.id: shape.frame for shape in picture.shapes}
    for shape in picture.shapes:
        cell = ET.SubElement(
            cells,
            "mxCell",
            {"id": f"n-{shape.id}", "value": node_value(shape.caption), "style": NODE_STYLES[shape.kind], "vertex": "1", "parent": f"g-{shape.frame}" if shape.frame is not None else "1"},
        )
        _geometry(cell, layout.nodes[shape.id])
    for position, link in enumerate(picture.links, start=1):
        shared = frames_of[link.source] if frames_of[link.source] == frames_of[link.target] else None
        cell = ET.SubElement(
            cells,
            "mxCell",
            {
                "id": f"e-{position}",
                "value": html.escape(link.caption),
                "style": EDGE_STYLE + ARROW_STYLES[link.arrow],
                "edge": "1",
                "parent": f"g-{shared}" if shared is not None else "1",
                "source": f"n-{link.source}",
                "target": f"n-{link.target}",
            },
        )
        ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})
    y = top
    for position, note in enumerate(picture.notes, start=1):
        cell = ET.SubElement(
            cells,
            "mxCell",
            {"id": f"note-{position}", "value": html.escape(note).replace("\n", "<br>"), "style": NODE_STYLES[NodeKind.NOTE], "vertex": "1", "parent": "1"},
        )
        height = max(60, (sum(max(1, -(-len(line) // 36)) for line in note.splitlines()) + 1) * 18)
        _geometry(cell, Box(layout.width, y, NOTE_WIDTH, height))
        y += height + ROW_GAP


def _geometry(cell: ET.Element, box: Box) -> None:
    ET.SubElement(cell, "mxGeometry", {"x": str(box.x), "y": str(box.y), "width": str(box.width), "height": str(box.height), "as": "geometry"})


def drawing_problems(content: str, pages: Sequence[Page]) -> list[str]:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as error:
        return [f"the file is not well-formed XML: {error}"]
    if root.tag != "mxfile":
        return [f"the root element is {root.tag}, not mxfile"]
    holders = root.findall("diagram")
    problems = []
    if len(holders) != len(pages):
        problems.append(f"the file has {len(holders)} pages, {len(pages)} were asked for")
    for holder, page in zip(holders, pages, strict=False):
        cells = holder.findall("./mxGraphModel/root/mxCell")
        ids = [cell.get("id") for cell in cells]
        known = set(ids)
        name = page.name
        if len(known) != len(ids):
            problems.append(f"page {name!r} repeats a cell id")
        if "0" not in known or "1" not in known:
            problems.append(f"page {name!r} lacks the root cells 0 and 1")
        for cell in cells:
            for reference in ("parent", "source", "target"):
                value = cell.get(reference)
                if value is not None and value not in known:
                    problems.append(f"page {name!r}: cell {cell.get('id')} points at {reference} {value}, which is not on the page")
            if cell.get("vertex") == "1" and cell.find("mxGeometry") is None:
                problems.append(f"page {name!r}: shape {cell.get('id')} has no geometry")
        if page.diagram is None:
            continue
        for node in page.diagram.nodes:
            if f"n-{node.id}" not in known:
                problems.append(f"page {name!r}: node {node.id} of the diagram is not drawn")
        drawn_edges = sum(1 for cell in cells if cell.get("edge") == "1")
        if drawn_edges != len(page.diagram.edges):
            problems.append(f"page {name!r}: {drawn_edges} connectors drawn for {len(page.diagram.edges)} edges")
    return problems


def drawio_content(content: str, page: int) -> Content:
    cells = ET.fromstring(content).findall("diagram")[page].findall("./mxGraphModel/root/mxCell")
    captions = {cell.get("id", ""): _drawn_caption(cell.get("value", "")) for cell in cells}
    shapes = [cell for cell in cells if cell.get("id", "").startswith("n-")]
    links = []
    for cell in cells:
        if cell.get("edge") == "1":
            style = cell.get("style", "")
            arrow = Arrow.NONE if "endArrow=none" in style else Arrow.BOTH if "startArrow=classic" in style else Arrow.FORWARD
            links.append((captions[cell.get("source", "")], captions[cell.get("target", "")], captions[cell.get("id", "")], str(arrow)))
    return Content(
        frames=tuple(sorted(caption for cell_id, caption in captions.items() if cell_id.startswith("g-"))),
        shapes=tuple(sorted((captions[cell.get("id", "")], captions[cell.get("parent", "")] if cell.get("parent", "").startswith("g-") else "") for cell in shapes)),
        links=tuple(sorted(links)),
        notes=tuple(sorted(caption for cell_id, caption in captions.items() if cell_id.startswith("note-"))),
    )


def _drawn_caption(value: str) -> str:
    return _plain(html.unescape(DRAWN_TAG.sub("", DRAWN_BREAK.sub(" ", value))))


def mermaid(diagram: Diagram) -> str:
    picture = picture_of(diagram)
    numbered = {shape.id: f"n{position}" for position, shape in enumerate(picture.shapes, start=1)}
    lines = ["flowchart LR"]

    def declared(shape: Shape) -> str:
        opening, closing = MERMAID_SHAPES.get(shape.kind, MERMAID_PLAIN)
        return f"{numbered[shape.id]}{opening}{_mermaid_text(shape.caption)}{closing}"

    for position, frame in enumerate(picture.frames, start=1):
        lines.append(f'    subgraph g{position}["{_mermaid_text(frame.caption)}"]')
        lines.extend(f"        {declared(shape)}" for shape in picture.shapes if shape.frame == frame.id)
        lines.append("    end")
    lines.extend(f"    {declared(shape)}" for shape in picture.shapes if shape.frame is None)
    for link in picture.links:
        label = f'|"{_mermaid_text(link.caption)}"|' if link.caption else ""
        lines.append(f"    {numbered[link.source]} {MERMAID_ARROWS[link.arrow]}{label} {numbered[link.target]}")
    lines.extend(f'    note{position}["{_mermaid_text(note)}"]' for position, note in enumerate(picture.notes, start=1))
    return "\n".join(lines) + "\n"


def mermaid_content(chart: str) -> Content:
    arrows = {sign: str(arrow) for arrow, sign in MERMAID_ARROWS.items()}
    frames: list[str] = []
    shapes: dict[str, tuple[str, str]] = {}
    notes: list[str] = []
    links: list[tuple[str, str, str, str]] = []
    inside = ""
    for line in (raw.strip() for raw in chart.splitlines()):
        if frame := MERMAID_FRAME.match(line):
            inside = _charted_caption(frame.group(2))
            frames.append(inside)
        elif line == "end":
            inside = ""
        elif shape := MERMAID_SHAPE.match(line):
            if shape.group(1).startswith("note"):
                notes.append(_charted_caption(shape.group(2)))
            else:
                shapes[shape.group(1)] = (_charted_caption(shape.group(2)), inside)
        elif link := MERMAID_LINK.match(line):
            links.append((shapes[link.group(1)][0], shapes[link.group(4)][0], _charted_caption(link.group(3) or ""), arrows[link.group(2)]))
    return Content(tuple(sorted(frames)), tuple(sorted(shapes.values())), tuple(sorted(links)), tuple(sorted(notes)))


def _mermaid_text(text: str) -> str:
    for plain, escaped in MERMAID_ESCAPES:
        text = text.replace(plain, escaped)
    return text.replace("\n", MERMAID_BREAK)


def _charted_caption(text: str) -> str:
    text = text.replace(MERMAID_BREAK, " ")
    for plain, escaped in reversed(MERMAID_ESCAPES):
        text = text.replace(escaped, plain)
    return _plain(text)
