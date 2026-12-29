import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from content_scraper.tasks.checks import build_check, safe_relative
from content_scraper.tasks.contract import TASKS_FILE, CodingTask, DesignTask, Diagram, load_tasks, save_tasks
from content_scraper.tasks.diagram import Page, content_differences, content_of, drawing_problems, drawio, drawio_content, mermaid, mermaid_content, picture_of
from content_scraper.tasks.render import (
    coding_solution_page,
    coding_task_page,
    design_solution_page,
    design_solution_pages,
    design_steering_page,
    design_task_page,
    design_task_pages,
)

CODING_DIRECTORY = "coding"
DESIGN_DIRECTORY = "design"
TASK_PAGE = "task.md"
SOLUTION_PAGE = "solution.md"
STEERING_PAGE = "steering.md"
TASK_DRAWING = "task.drawio"
SOLUTION_DRAWING = "solution.drawio"
STARTER_DIRECTORY = "starter"
DRAWIO_APP = Path("/Applications/Draw.io.app/Contents/MacOS/draw.io")
RENDER_TIMEOUT_SECONDS = 120

Task = CodingTask | DesignTask


def task_directory(home: Path, task: Task) -> Path:
    return home / (CODING_DIRECTORY if isinstance(task, CodingTask) else DESIGN_DIRECTORY) / task.id


def write_task(home: Path, task: Task) -> None:
    directory = task_directory(home, task)
    directory.mkdir(parents=True, exist_ok=True)
    if isinstance(task, CodingTask):
        (directory / TASK_PAGE).write_text(coding_task_page(task), encoding="utf-8")
        (directory / SOLUTION_PAGE).write_text(coding_solution_page(task), encoding="utf-8")
        for code in task.starter:
            target = directory / STARTER_DIRECTORY / safe_relative(code.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_with_newline(code.content), encoding="utf-8")
        return
    (directory / TASK_PAGE).write_text(design_task_page(task), encoding="utf-8")
    (directory / STEERING_PAGE).write_text(design_steering_page(task), encoding="utf-8")
    (directory / SOLUTION_PAGE).write_text(design_solution_page(task), encoding="utf-8")
    (directory / TASK_DRAWING).write_text(drawio(design_task_pages(task)), encoding="utf-8")
    (directory / SOLUTION_DRAWING).write_text(drawio(design_solution_pages(task)), encoding="utf-8")
    for position, diagram in enumerate(task.supplied_diagrams, start=1):
        (directory / f"given-{position}.mmd").write_text(mermaid(diagram), encoding="utf-8")
    for position, diagram in enumerate(task.solution.diagrams, start=1):
        (directory / f"solution-{position}.mmd").write_text(mermaid(diagram), encoding="utf-8")


def merged(home: Path, built: Sequence[Task], whole: bool) -> tuple[tuple[CodingTask, ...], tuple[DesignTask, ...]]:
    path = home / TASKS_FILE
    kept: dict[str, Task] = {}
    if not whole and path.exists():
        stored = load_tasks(path)
        kept = {task.id: task for task in (*stored.coding, *stored.design)}
    kept.update({task.id: task for task in built})
    ordered = sorted(kept.values(), key=lambda task: task.id)
    return tuple(task for task in ordered if isinstance(task, CodingTask)), tuple(task for task in ordered if isinstance(task, DesignTask))


def store(home: Path, built: Sequence[Task], whole: bool, generated_at: datetime) -> None:
    coding, design = merged(home, built, whole)
    for task in built:
        write_task(home, task)
    save_tasks(home / TASKS_FILE, coding, design, generated_at)


def problems_of(home: Path, task: Task, render: bool) -> list[str]:
    directory = task_directory(home, task)
    problems = [f"evidence frame {item.frame} is not on disk" for item in task.evidence if not (home / item.frame).exists()]
    if not (directory / TASK_PAGE).exists() or not (directory / SOLUTION_PAGE).exists():
        problems.append("the task or the solution page is not on disk")
    if isinstance(task, CodingTask):
        for code in task.starter:
            target = directory / STARTER_DIRECTORY / safe_relative(code.path)
            if not target.exists() or target.read_text(encoding="utf-8") != _with_newline(code.content):
                problems.append(f"starter file {code.path} on disk differs from the task file")
        again = build_check(task.starter)
        if again.state is not task.validation.build.state:
            problems.append(f"the starter code is recorded as {task.validation.build.state}, a new build says {again.state}")
        return problems
    for name, pages in ((TASK_DRAWING, design_task_pages(task)), (SOLUTION_DRAWING, design_solution_pages(task))):
        drawing = directory / name
        if not drawing.exists():
            problems.append(f"{name} is not on disk")
            continue
        content = drawing.read_text(encoding="utf-8")
        found = drawing_problems(content, pages)
        problems += [f"{name}: {problem}" for problem in found]
        if not found:
            for index, page in enumerate(pages):
                if page.diagram is not None:
                    differences = content_differences(content_of(picture_of(page.diagram)), drawio_content(content, index))
                    problems += [f"{name}: page {page.name!r} {difference}" for difference in differences]
        if render:
            problems += [f"{name}: {problem}" for problem in rendering_problems(drawing, pages)]
    for name, diagram in charts_of(task):
        chart = directory / name
        if not chart.exists():
            problems.append(f"{name} is not on disk")
            continue
        problems += [f"{name}: {difference}" for difference in content_differences(content_of(picture_of(diagram)), mermaid_content(chart.read_text(encoding="utf-8")))]
    return problems


def charts_of(task: DesignTask) -> list[tuple[str, Diagram]]:
    given = [(f"given-{position}.mmd", diagram) for position, diagram in enumerate(task.supplied_diagrams, start=1)]
    return given + [(f"solution-{position}.mmd", diagram) for position, diagram in enumerate(task.solution.diagrams, start=1)]


def rendering_problems(drawing: Path, pages: Sequence[Page]) -> list[str]:
    if not DRAWIO_APP.exists():
        return [f"draw.io is not installed at {DRAWIO_APP}"]
    problems = []
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / drawing.name
        shutil.copyfile(drawing, copy)
        for index, page in enumerate(pages):
            picture = Path(scratch) / f"page-{index}.png"
            finished = subprocess.run(
                [str(DRAWIO_APP), "-x", "-f", "png", "-p", str(index), "-o", str(picture), str(copy)],
                capture_output=True,
                timeout=RENDER_TIMEOUT_SECONDS,
                check=False,
            )
            if finished.returncode != 0 or not picture.exists() or picture.stat().st_size == 0:
                problems.append(f"draw.io could not export page {page.name!r}")
    return problems


def _with_newline(content: str) -> str:
    return content if content.endswith("\n") else f"{content}\n"
