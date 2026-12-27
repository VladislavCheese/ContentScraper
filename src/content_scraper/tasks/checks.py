import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from content_scraper.tasks.compose import Draft, Seen
from content_scraper.tasks.contract import Build, BuildCheck, Verdict
from content_scraper.tasks.model import Model, Question

AUDIT_STAGE = "audit"
SOLVE_STAGE = "solve"
BUILD_TIMEOUT_SECONDS = 120
BUILD_OUTPUT_CHARS = 1500
GO_NAMES = ("go", "golang")
PYTHON_NAMES = ("python", "python3")
GO_MAIN = re.compile(r"^func main\(", re.MULTILINE)
GO_DECLARATION = re.compile(r"^(func|type|import) ", re.MULTILINE)
FRAGMENT_NOTE = "the code on the screen is a fragment without a package clause"

AUDIT = """You check a practice task that was written from the recording of a job interview. You did not write it. You get what was said (every line starts with its second), frames of the shared screen as image files in the current directory (t01234.jpg was taken at second 1234), and the task as JSON. Open every listed frame with the Read tool before you answer.

Report only what you can point at in the recording.
- `unsupported`: every statement, constraint, clarification, example, number or requirement in the task that neither the speech nor a frame supports. The `solution` part may contain the writer's own outline of the expected solution; there, flag only claims about what the candidate or the interviewer did that the recording contradicts.
- `misread`: every place where code, a schema, an example or other text copied from the screen differs from the frame it cites: a wrong or missing character, line, name, number, indentation that changes meaning. Quote what is on the screen and what the task has. Read the frame yourself first, then compare.
- `diagram`: for every diagram in the task, compare with its frame shape by shape and arrow by arrow: a shape that is on the frame and not in the task, a shape in the task that is not on the frame, a wrong label, a missing arrow, an arrow with the wrong direction or label, a shape in the wrong group. Ignore the palette and the interface of the drawing tool.
- `omitted`: what the interviewer gave for the task (a condition, a limit, an answer to a clarifying question, an example, a follow-up request) that the task lacks.
- `leaked`: anything in the part shown to the solver (statement, constraints, clarifications, examples, starting code, requirements, supplied diagrams and texts) that gives away the solution the candidate reached and was not given by the interviewer.
- `differences`: places where the screen and the speech disagree about the task and the task does not list them.
Each finding is one sentence that names the place in the task and the second or the frame in the recording. Empty lists mean the task matches the recording."""

SOLVE_CODING = """You are a software engineer handed a practice coding task. You have only the text below - no recording, no author to ask. Try to actually do it: write the solution, or for a task about given code work out the answer.
Then judge the task text itself:
- `verdict`: "sufficient" when you could do the task as written; "sufficient with assumptions" when you could do it only after assuming something the text does not say; "insufficient" when something needed is absent and no reasonable assumption replaces it (code that is referred to and not shown, an input format never described, a goal that is not stated).
- `assumptions`: each thing you had to assume, as a question the task should have answered.
- `missing`: each thing that is absent and blocks the work.
- `answer`: your solution or answer, brief.
Open-ended choices that an interviewer would expect the candidate to ask about or decide are not defects when the task says they are open. When the text ends with a list of what could not be recovered from the recording, decide for each item whether the task can be done without it; an item you cannot do without goes to `missing`. Judge only whether the text is enough to work on."""

SOLVE_DESIGN = """You are a software engineer handed a practice system-design task. You have only the text below - no recording, no author to ask. Start designing: decide what you would clarify, estimate the load, sketch the components.
Then judge the task text itself:
- `verdict`: "sufficient" when the statement and requirements are enough to start and carry a design; "sufficient with assumptions" when you can start only after assuming something basic the text does not say; "insufficient" when it is not clear what is to be designed or for what load and use.
- `assumptions`: each thing you had to assume, as a question the task should have answered.
- `missing`: each thing that is absent and blocks the work.
- `answer`: the outline of your design in a few sentences.
A design task is open by nature: numbers a candidate is expected to ask for or estimate are not defects when the task says so or gives the interviewer's answers as clarifications. When the text ends with a list of what could not be recovered from the recording, decide for each item whether the task can be done without it; an item you cannot do without goes to `missing`. Judge only whether the text is enough to work on."""


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AuditReply(_Reply):
    unsupported: tuple[str, ...]
    misread: tuple[str, ...]
    diagram: tuple[str, ...]
    omitted: tuple[str, ...]
    leaked: tuple[str, ...]
    differences: tuple[str, ...]

    def findings(self) -> list[str]:
        named = (
            ("Not in the recording", self.unsupported),
            ("Copied wrongly from the screen", self.misread),
            ("Diagram differs from its frame", self.diagram),
            ("Given in the recording and absent from the task", self.omitted),
            ("Gives away the solution", self.leaked),
            ("Screen and speech disagree", self.differences),
        )
        return [f"{name}: {finding}" for name, group in named for finding in group]


class Solved(_Reply):
    verdict: Verdict
    assumptions: tuple[str, ...]
    missing: tuple[str, ...]
    answer: str = Field(min_length=1)

    @model_validator(mode="after")
    def _insufficient_names_what_is_missing(self) -> Self:
        if self.verdict is Verdict.INSUFFICIENT and not self.missing:
            raise ValueError("a verdict of insufficient names what is missing")
        return self

    def questions(self) -> list[str]:
        asked = [f"A solver had to assume: {item}" for item in self.assumptions]
        return asked + [f"A solver could not find: {item}" for item in self.missing]


def audit(model: Model, seen: Seen, draft: Draft) -> AuditReply:
    cited = tuple(name for name in seen.names() if name in set(draft.cited_frames()))
    frames = "\n".join(cited)
    request = "\n\n".join(
        [
            f"Frames of the screen in the current directory:\n{frames}" if cited else "The task cites no frames of the screen.",
            f"Speech:\n{seen.speech}",
            f"The task:\n{draft.model_dump_json(indent=1)}",
        ]
    )
    reply = model.answer(
        Question(
            stage=AUDIT_STAGE,
            label=f"audit {seen.label}",
            system=AUDIT,
            request=request,
            schema=AuditReply.model_json_schema(),
            effort="high",
            frames_directory=seen.frames_directory,
            frames=cited,
            must_open=cited,
        )
    )
    return AuditReply.model_validate(reply)


def solve(model: Model, label: str, task_text: str, coding: bool) -> Solved:
    reply = model.answer(
        Question(
            stage=SOLVE_STAGE,
            label=f"solve {label}",
            system=SOLVE_CODING if coding else SOLVE_DESIGN,
            request=task_text,
            schema=Solved.model_json_schema(),
            effort="high",
        )
    )
    return Solved.model_validate(reply)


class _Code(Protocol):
    path: str
    language: str
    content: str


def build_check(starter: Sequence[_Code]) -> BuildCheck:
    if not starter:
        return BuildCheck(state=Build.NO_CODE, tool=None, output="")
    languages = {code.language.strip().lower() for code in starter}
    if languages <= set(GO_NAMES):
        return _go_build(starter)
    if languages <= set(PYTHON_NAMES):
        return _python_build(starter)
    return BuildCheck(state=Build.NO_TOOL, tool=None, output=f"no build tool is set up for {', '.join(sorted(languages))}")


def _go_build(files: Sequence[_Code]) -> BuildCheck:
    if any(not _has_package_clause(code.content) for code in files):
        return _go_fragments(files)
    go = shutil.which("go")
    if go is None:
        return BuildCheck(state=Build.NO_TOOL, tool=None, output="go is not installed")
    separate = sum(1 for code in files if GO_MAIN.search(code.content)) > 1
    programs = [[code] for code in files] if separate else [list(files)]
    failures: list[str] = []
    remarks: list[str] = []
    for program in programs:
        failed, output = _go_program(go, program)
        if output:
            (failures if failed else remarks).append(f"{program[0].path}:\n{output}" if separate else output)
    if failures:
        return BuildCheck(state=Build.FAILS, tool="go build", output="\n".join(failures)[:BUILD_OUTPUT_CHARS])
    return BuildCheck(state=Build.BUILDS, tool="go build, go vet", output="\n".join(remarks)[:BUILD_OUTPUT_CHARS])


def _go_program(go: str, files: Sequence[_Code]) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        environment = {
            "PATH": os.environ["PATH"],
            "HOME": scratch,
            "GOCACHE": str(root / ".cache"),
            "GOPATH": str(root / ".gopath"),
            "GOPROXY": "off",
            "GOFLAGS": "-mod=mod",
            "GOWORK": "off",
            "GOTOOLCHAIN": "local",
        }
        written = _written(root, files)
        if not any(path.name == "go.mod" for path in written):
            version = _finished([go, "env", "GOVERSION"], root, environment).stdout.strip().removeprefix("go")
            (root / "go.mod").write_text(f"module task\n\ngo {version}\n", encoding="utf-8")
        built = _finished([go, "build", "./..."], root, environment)
        if built.returncode != 0:
            return True, _trimmed(built.stderr or built.stdout, scratch)
        vetted = _finished([go, "vet", "./..."], root, environment)
        return False, _trimmed(vetted.stderr or vetted.stdout, scratch) if vetted.returncode != 0 else ""


def _go_fragments(files: Sequence[_Code]) -> BuildCheck:
    gofmt = shutil.which("gofmt")
    if gofmt is None or any(_has_package_clause(code.content) for code in files):
        return BuildCheck(state=Build.FRAGMENT, tool=None, output=FRAGMENT_NOTE)
    broken = [f"{code.path}: {errors}" for code in files if (errors := _fragment_errors(gofmt, code.content))]
    if broken:
        return BuildCheck(state=Build.FRAGMENT, tool="gofmt", output=f"{FRAGMENT_NOTE}; it is not valid Go syntax even with one added\n" + "\n".join(broken)[:BUILD_OUTPUT_CHARS])
    return BuildCheck(state=Build.FRAGMENT, tool="gofmt", output=f"{FRAGMENT_NOTE}; the syntax is valid Go once one is added")


def _fragment_errors(gofmt: str, content: str) -> str:
    as_declarations = _syntax_errors(gofmt, f"package main; {content}\n")
    if not as_declarations:
        return ""
    as_statements = _syntax_errors(gofmt, f"package main; func main() {{ {content}\n}}\n")
    if not as_statements:
        return ""
    return as_declarations if GO_DECLARATION.search(content) else as_statements


def _syntax_errors(gofmt: str, source: str) -> str:
    finished = subprocess.run([gofmt, "-e"], input=source, env={"PATH": os.environ["PATH"]}, capture_output=True, encoding="utf-8", timeout=BUILD_TIMEOUT_SECONDS, check=False)
    return finished.stderr.replace("<standard input>:", "line ").strip() if finished.returncode != 0 else ""


def _finished(command: Sequence[str], root: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=root, env=environment, capture_output=True, encoding="utf-8", timeout=BUILD_TIMEOUT_SECONDS, check=False)


def _python_build(files: Sequence[_Code]) -> BuildCheck:
    python = shutil.which("python3")
    if python is None:
        return BuildCheck(state=Build.NO_TOOL, tool=None, output="python3 is not installed")
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        for path in _written(root, files):
            finished = subprocess.run(
                [python, "-I", "-c", "import ast, sys; ast.parse(open(sys.argv[1], encoding='utf-8').read(), sys.argv[1])", str(path)],
                cwd=root,
                env={"PATH": os.environ["PATH"]},
                capture_output=True,
                encoding="utf-8",
                timeout=BUILD_TIMEOUT_SECONDS,
                check=False,
            )
            if finished.returncode != 0:
                return BuildCheck(state=Build.FAILS, tool="python3 ast.parse", output=_trimmed(finished.stderr, scratch))
    return BuildCheck(state=Build.BUILDS, tool="python3 ast.parse", output="")


def _written(root: Path, files: Sequence[_Code]) -> list[Path]:
    written = []
    for code in files:
        target = root / safe_relative(code.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code.content if code.content.endswith("\n") else f"{code.content}\n", encoding="utf-8")
        written.append(target)
    return written


def safe_relative(path: str) -> Path:
    parts = [part for part in PurePosixPath(path.replace("\\", "/")).parts if part not in ("/", "..", ".")]
    if not parts:
        raise ValueError(f"{path!r} is not a file path")
    return Path(*parts)


def _has_package_clause(content: str) -> bool:
    return any(line.startswith("package ") for line in content.splitlines())


def _trimmed(output: str, scratch: str) -> str:
    return output.replace(scratch, "").strip()[:BUILD_OUTPUT_CHARS]
