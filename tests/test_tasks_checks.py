import shutil
from pathlib import Path

import pytest

from content_scraper.tasks.checks import AuditReply, Solved, audit, build_check, safe_relative, solve
from content_scraper.tasks.compose import CodeDraft, CodingDraft, Seen
from content_scraper.tasks.contract import Build, Verdict
from content_scraper.tasks.frames import Frame
from test_tasks_support import GO_PROGRAM, NO_FINDINGS, SOLVED, ScriptedModel, coding_reply

needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="go is not installed")


def code(content: str, path: str = "main.go", language: str = "Go") -> CodeDraft:
    return CodeDraft(path=path, language=language, content=content, frame=None)


@needs_go
def test_a_whole_go_program_builds():
    check = build_check([code(GO_PROGRAM)])

    assert check.state is Build.BUILDS
    assert check.tool == "go build, go vet"


@needs_go
def test_go_code_that_does_not_compile_is_reported_with_the_compiler_output():
    check = build_check([code(GO_PROGRAM.replace("return 0", "return"))])

    assert check.state is Build.FAILS
    assert check.tool == "go build"
    assert "main.go" in check.output
    assert "/var/" not in check.output and "/tmp/" not in check.output


@needs_go
def test_go_code_that_only_vet_rejects_is_reported():
    suspicious = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Printf("%d\\n", "text")\n}\n'

    check = build_check([code(suspicious)])

    assert check.state is Build.FAILS
    assert check.tool == "go vet"


@needs_go
def test_a_go_program_that_needs_a_module_from_the_network_fails_without_fetching_it():
    needs_module = 'package main\n\nimport "github.com/example/absent"\n\nfunc main() { absent.Run() }\n'

    assert build_check([code(needs_module)]).state is Build.FAILS


def test_a_go_fragment_is_not_wrapped_into_a_program():
    check = build_check([code("func sum(values []int) int {\n\treturn 0\n}\n")])

    assert check.state is Build.FRAGMENT


def test_a_task_without_starting_code_has_nothing_to_build():
    assert build_check([]).state is Build.NO_CODE


def test_python_code_is_parsed_and_not_run(tmp_path):
    marker = tmp_path / "ran"
    harmless = build_check([code(f"open({str(marker)!r}, 'w').write('x')\n", "main.py", "Python")])
    broken = build_check([code("def broken(:\n    pass\n", "main.py", "python")])

    assert harmless.state is Build.BUILDS
    assert not marker.exists()
    assert broken.state is Build.FAILS


def test_a_language_without_a_tool_is_said_to_be_unchecked():
    check = build_check([code("SELECT 1;", "query.sql", "SQL")])

    assert check.state is Build.NO_TOOL
    assert "sql" in check.output


def test_a_file_path_from_the_screen_cannot_leave_the_directory():
    assert safe_relative("../../etc/passwd") == Path("etc/passwd")
    assert safe_relative("/abs/cmd/main.go") == Path("abs/cmd/main.go")
    assert safe_relative("cmd\\app\\main.go") == Path("cmd/app/main.go")
    with pytest.raises(ValueError):
        safe_relative("../..")


def seen(directory: Path) -> Seen:
    for name in ("t00000.jpg", "t00030.jpg"):
        (directory / name).write_bytes(name.encode())
    return Seen("lc-0001", "[0] here is the code", directory, (Frame("t00000.jpg", 0), Frame("t00030.jpg", 30)))


def test_the_auditor_gets_only_the_cited_frames_and_must_open_them(tmp_path):
    model = ScriptedModel({"audit": [NO_FINDINGS | {"misread": ["line 3 has fmt.Print on the screen"], "leaked": ["the statement names the answer"]}]})

    reply = audit(model, seen(tmp_path), CodingDraft.model_validate(coding_reply()))

    asked = model.asked[0]
    assert asked.frames == ("t00000.jpg",) and asked.must_open == ("t00000.jpg",)
    assert "t00030.jpg" not in asked.request
    assert reply.findings() == [
        "Copied wrongly from the screen: line 3 has fmt.Print on the screen",
        "Gives away the solution: the statement names the answer",
    ]


def test_an_audit_without_findings_is_empty():
    assert AuditReply.model_validate(NO_FINDINGS).findings() == []


def test_the_solver_sees_only_the_task_text():
    model = ScriptedModel({"solve": [SOLVED | {"verdict": "sufficient with assumptions", "assumptions": ["Is the input sorted?"], "missing": ["the file format"]}]})

    solved = solve(model, "lc-0001", "The task text", coding=True)

    asked = model.asked[0]
    assert asked.request == "The task text" and asked.frames_directory is None
    assert solved.verdict is Verdict.ASSUMPTIONS
    assert solved.questions() == ["A solver had to assume: Is the input sorted?", "A solver could not find: the file format"]


def test_a_design_task_is_judged_as_a_design_task():
    model = ScriptedModel({"solve": [SOLVED, SOLVED]})

    solve(model, "sd-0001", "text", coding=False)
    solve(model, "lc-0001", "text", coding=True)

    assert "system-design" in model.asked[0].system and "coding task" in model.asked[1].system
    assert Solved.model_validate(SOLVED).questions() == []


def test_a_verdict_of_insufficient_names_what_is_missing():
    with pytest.raises(ValueError, match="names what is missing"):
        Solved.model_validate(SOLVED | {"verdict": "insufficient"})
