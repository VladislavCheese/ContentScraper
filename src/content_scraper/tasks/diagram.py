import html
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass

from content_scraper.tasks.contract import Arrow, Diagram, NodeKind

HOST = "content-scraper"
PAGE_WIDTH = 1169
PAGE_HEIGHT = 827
MARGIN = 40
COLUMN_GAP = 90
ROW_GAP = 40
GROUP_PADDING = 30
GROUP_HEADER = 30
NODE_HEIGHT = 60
MIN_NODE_WIDTH = 120
MAX_NODE_WIDTH = 260
LABEL_CHAR_WIDTH = 8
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
EDGE_STYLE = "edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;"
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
class Layout:
    nodes: dict[str, Box]
    groups: dict[str, Box]
    width: int
    height: int


def layers_of(ids: Sequence[str], edges: Sequence[tuple[str, str]]) -> list[list[str]]:
    following: dict[str, list[str]] = {item: [] for item in ids}
    for source, target in edges:
        if source != target and target not in following[source]:
            following[source].append(target)
    state: dict[str, int] = {}
    forward: list[tuple[str, str]] = []

    def visit(start: str) -> None:
        stack = [(start, iter(following[start]))]
        state[start] = 1
        while stack:
            current, rest = stack[-1]
            advanced = False
            for target in rest:
                if state.get(target) == 1:
                    continue
                forward.append((current, target))
                if target not in state:
                    state[target] = 1
                    stack.append((target, iter(following[target])))
                    advanced = True
                    break
            if not advanced:
                state[current] = 2
                stack.pop()

    for item in ids:
        if item not in state:
            visit(item)
    depth = {item: 0 for item in ids}
    for _ in ids:
        moved = False
        for source, target in forward:
            if depth[target] < depth[source] + 1:
                depth[target] = depth[source] + 1
                moved = True
        if not moved:
            break
    layers: list[list[str]] = [[] for _ in range(max(depth.values(), default=-1) + 1)]
    for item in ids:
        layers[depth[item]].append(item)
    order = {item: position for layer in layers for position, item in enumerate(layer)}
    before: dict[str, list[str]] = {item: [] for item in ids}
    for source, target in forward:
        before[target].append(source)
    for layer in layers[1:]:
        layer.sort(key=lambda item: (sum(order[source] for source in before[item]) / len(before[item]) if before[item] else order[item], order[item]))
        for position, item in enumerate(layer):
            order[item] = position
    return layers


def _placed(layers: Sequence[Sequence[str]], sizes: dict[str, tuple[int, int]], left: int, top: int) -> tuple[dict[str, Box], int, int]:
    boxes: dict[str, Box] = {}
    x = left
    bottom = top
    for layer in layers:
        width = max(sizes[item][0] for item in layer)
        y = top
        for item in layer:
            item_width, item_height = sizes[item]
            boxes[item] = Box(x + (width - item_width) // 2, y, item_width, item_height)
            y += item_height + ROW_GAP
        bottom = max(bottom, y - ROW_GAP)
        x += width + COLUMN_GAP
    return boxes, x - COLUMN_GAP - left if layers else 0, bottom - top


def node_size(label: str, kind: NodeKind) -> tuple[int, int]:
    longest = max((len(line) for line in label.splitlines()), default=0)
    width = min(MAX_NODE_WIDTH, max(MIN_NODE_WIDTH, longest * LABEL_CHAR_WIDTH + 30))
    lines = max(1, sum(max(1, -(-len(line) * LABEL_CHAR_WIDTH // (width - 30))) for line in label.splitlines()))
    height = max(NODE_HEIGHT + (20 if kind in TALL_KINDS else 0), lines * 18 + 24)
    return width, height


def laid_out(diagram: Diagram, top: int = MARGIN) -> Layout:
    owner = {node.id: node.group for node in diagram.nodes}
    sizes = {node.id: node_size(node.label, node.kind) for node in diagram.nodes}
    pairs = [(edge.source, edge.target) for edge in diagram.edges]
    inner: dict[str, dict[str, Box]] = {}
    cluster_sizes: dict[str, tuple[int, int]] = {}
    clusters: list[str] = []
    for group in diagram.groups:
        members = [node.id for node in diagram.nodes if node.group == group.id]
        if not members:
            continue
        layers = layers_of(members, [(source, target) for source, target in pairs if owner[source] == group.id and owner[target] == group.id])
        boxes, width, height = _placed(layers, sizes, GROUP_PADDING, GROUP_HEADER + GROUP_PADDING)
        inner[group.id] = boxes
        cluster_sizes[_cluster(group.id)] = (width + 2 * GROUP_PADDING, height + GROUP_HEADER + 2 * GROUP_PADDING)
        clusters.append(_cluster(group.id))
    free = [node.id for node in diagram.nodes if node.group is None or node.group not in inner]
    for node_id in free:
        cluster_sizes[node_id] = sizes[node_id]

    def top_level(node_id: str) -> str:
        group = owner[node_id]
        return _cluster(group) if group is not None and group in inner else node_id

    outer_ids = _in_first_appearance([top_level(node.id) for node in diagram.nodes])
    outer_edges = [(top_level(source), top_level(target)) for source, target in pairs if top_level(source) != top_level(target)]
    outer_boxes, width, height = _placed(layers_of(outer_ids, outer_edges), cluster_sizes, MARGIN, top)
    nodes = {node_id: outer_boxes[node_id] for node_id in free}
    groups: dict[str, Box] = {}
    for group_id, boxes in inner.items():
        groups[group_id] = outer_boxes[_cluster(group_id)]
        nodes.update(boxes)
    return Layout(nodes, groups, width + 2 * MARGIN, top + height + MARGIN)


def _cluster(group_id: str) -> str:
    return f"\x00group:{group_id}"


def _in_first_appearance(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(items))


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
    for group in diagram.groups:
        if group.id not in layout.groups:
            continue
        cell = ET.SubElement(cells, "mxCell", {"id": f"g-{group.id}", "value": html.escape(group.label), "style": GROUP_STYLE, "vertex": "1", "parent": "1"})
        _geometry(cell, layout.groups[group.id])
    for node in diagram.nodes:
        parent = f"g-{node.group}" if node.group is not None and node.group in layout.groups else "1"
        cell = ET.SubElement(
            cells,
            "mxCell",
            {"id": f"n-{node.id}", "value": html.escape(node.label).replace("\n", "<br>"), "style": NODE_STYLES[node.kind], "vertex": "1", "parent": parent},
        )
        _geometry(cell, layout.nodes[node.id])
    groups_of = {node.id: node.group for node in diagram.nodes}
    for position, edge in enumerate(diagram.edges, start=1):
        shared = groups_of[edge.source] if groups_of[edge.source] == groups_of[edge.target] else None
        parent = f"g-{shared}" if shared is not None and shared in layout.groups else "1"
        cell = ET.SubElement(
            cells,
            "mxCell",
            {
                "id": f"e-{position}",
                "value": html.escape(edge.label),
                "style": EDGE_STYLE + ARROW_STYLES[edge.arrow],
                "edge": "1",
                "parent": parent,
                "source": f"n-{edge.source}",
                "target": f"n-{edge.target}",
            },
        )
        ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})
    y = top
    for position, text in enumerate(diagram.texts, start=1):
        cell = ET.SubElement(
            cells,
            "mxCell",
            {"id": f"note-{position}", "value": html.escape(text).replace("\n", "<br>"), "style": NODE_STYLES[NodeKind.NOTE], "vertex": "1", "parent": "1"},
        )
        height = max(60, (sum(max(1, -(-len(line) // 36)) for line in text.splitlines()) + 1) * 18)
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


def mermaid(diagram: Diagram) -> str:
    numbered = {node.id: f"n{position}" for position, node in enumerate(diagram.nodes, start=1)}
    lines = ["flowchart LR"]

    def declared(node_id: str) -> str:
        node = next(item for item in diagram.nodes if item.id == node_id)
        opening, closing = MERMAID_SHAPES.get(node.kind, MERMAID_PLAIN)
        return f"{numbered[node_id]}{opening}{_mermaid_text(node.label or node.id)}{closing}"

    grouped = {group.id for group in diagram.groups}
    for position, group in enumerate(diagram.groups, start=1):
        members = [node.id for node in diagram.nodes if node.group == group.id]
        if not members:
            continue
        lines.append(f'    subgraph g{position}["{_mermaid_text(group.label or group.id)}"]')
        lines.extend(f"        {declared(node_id)}" for node_id in members)
        lines.append("    end")
    lines.extend(f"    {declared(node.id)}" for node in diagram.nodes if node.group is None or node.group not in grouped)
    for edge in diagram.edges:
        label = f'|"{_mermaid_text(edge.label)}"|' if edge.label else ""
        lines.append(f"    {numbered[edge.source]} {MERMAID_ARROWS[edge.arrow]}{label} {numbered[edge.target]}")
    return "\n".join(lines) + "\n"


def _mermaid_text(text: str) -> str:
    return text.replace('"', "#quot;").replace("\n", "<br/>")
