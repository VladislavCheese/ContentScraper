import hashlib
import json
import logging
import os
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from content_scraper.stages.extract import (
    VARIABLE_PREFIXES_HIDDEN_FROM_CLI,
    Effort,
    ExtractError,
    claude_code_output,
)

logger = logging.getLogger(__name__)

READ_TOOL = "Read"


class ModelError(Exception):
    pass


@dataclass(frozen=True)
class Question:
    stage: str
    label: str
    system: str
    request: str
    schema: dict
    effort: Effort
    frames_directory: Path | None = None
    frames: tuple[str, ...] = ()
    must_open: tuple[str, ...] = ()


class Model(Protocol):
    def answer(self, question: Question) -> object: ...


class ClaudeCode:
    def __init__(self, executable: str, model: str, timeout_seconds: float):
        self._executable = executable
        self._model = model
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return self._model

    def answer(self, question: Question) -> object:
        if question.frames_directory is None:
            try:
                return claude_code_output(
                    executable=self._executable,
                    model=self._model,
                    effort=question.effort,
                    timeout_seconds=self._timeout_seconds,
                    system_prompt=question.system,
                    schema=question.schema,
                    request=question.request,
                    label=question.label,
                )
            except ExtractError as error:
                raise ModelError(str(error)) from error
        return self._answer_with_frames(question, question.frames_directory)

    def _answer_with_frames(self, question: Question, directory: Path) -> object:
        command = [
            self._executable,
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            self._model,
            "--effort",
            question.effort,
            "--system-prompt",
            question.system,
            "--json-schema",
            json.dumps(question.schema),
            "--tools",
            READ_TOOL,
            "--allowedTools",
            READ_TOOL,
            "--strict-mcp-config",
            "--safe-mode",
            "--disable-slash-commands",
            "--no-session-persistence",
        ]
        environment = {name: value for name, value in os.environ.items() if not name.startswith(VARIABLE_PREFIXES_HIDDEN_FROM_CLI)}
        started = time.monotonic()
        try:
            finished = subprocess.run(
                command,
                input=question.request,
                capture_output=True,
                encoding="utf-8",
                cwd=directory,
                env=environment,
                timeout=self._timeout_seconds,
            )
        except FileNotFoundError as error:
            raise ModelError(f"{question.label}: there is no Claude Code CLI at {self._executable}") from error
        except subprocess.TimeoutExpired as error:
            raise ModelError(f"{question.label}: the Claude Code CLI did not finish in {self._timeout_seconds:g} seconds") from error
        logger.info("%s: the Claude Code CLI took %.0f seconds", question.label, time.monotonic() - started)
        try:
            events = [json.loads(line) for line in finished.stdout.splitlines() if line.strip()]
        except json.JSONDecodeError as error:
            raise ModelError(f"{question.label}: the Claude Code CLI exited with {finished.returncode} and printed a line that is not JSON") from error
        if finished.returncode != 0:
            raise ModelError(f"{question.label}: the Claude Code CLI exited with {finished.returncode}: {failure_of(events) or finished.stderr[:300]}")
        return frames_run_output(events, question.must_open, question.label)


def failure_of(events: Sequence[object]) -> str:
    results = [event for event in events if isinstance(event, dict) and event.get("type") == "result"]
    if not results:
        return ""
    return f"subtype {results[-1].get('subtype')!r}: {str(results[-1].get('result'))[:300]}"


def frames_run_output(events: Sequence[object], must_open: Sequence[str], label: str) -> object:
    asked: dict[str, str] = {}
    opened: set[str] = set()
    result: dict | None = None
    for event in events:
        if not isinstance(event, dict):
            raise ModelError(f"{label}: the Claude Code CLI printed an event that is not an object")
        kind = event.get("type")
        if kind == "assistant":
            for block in event["message"]["content"]:
                if block.get("type") == "tool_use" and block.get("name") == READ_TOOL:
                    asked[block["id"]] = Path(block["input"]["file_path"]).name
        elif kind == "user":
            content = event["message"]["content"]
            if isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_result" and block.get("tool_use_id") in asked and not block.get("is_error"):
                        opened.add(asked[block["tool_use_id"]])
        elif kind == "result":
            result = event
    if result is None:
        raise ModelError(f"{label}: the Claude Code CLI printed no result")
    if result.get("is_error") is not False or result.get("subtype") != "success":
        raise ModelError(f"{label}: the Claude Code CLI run failed with subtype {result.get('subtype')!r}: {str(result.get('result'))[:300]}")
    if "structured_output" not in result:
        raise ModelError(f"{label}: the Claude Code CLI returned no structured output: {str(result.get('result'))[:300]}")
    unopened = sorted(set(must_open) - opened)
    if unopened:
        raise ModelError(f"{label}: the model answered without opening {', '.join(unopened)}")
    return result["structured_output"]


class Persistent:
    def __init__(self, model: Model, attempts: int, pause_seconds: float):
        self._model = model
        self._attempts = attempts
        self._pause_seconds = pause_seconds

    def answer(self, question: Question) -> object:
        for attempt in range(1, self._attempts):
            try:
                return self._model.answer(question)
            except ModelError as error:
                logger.warning("attempt %d of %d failed: %s", attempt, self._attempts, error)
                time.sleep(self._pause_seconds)
        return self._model.answer(question)


class Remembered:
    def __init__(self, model: Model, model_name: str, directory: Path):
        self._model = model
        self._model_name = model_name
        self._directory = directory

    def answer(self, question: Question) -> object:
        path = self._directory / question.stage / f"{self._key(question)}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))["reply"]
        reply = self._model.answer(question)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.name}.part")
        partial.write_text(json.dumps({"label": question.label, "reply": reply}, ensure_ascii=False, indent=2), encoding="utf-8")
        partial.replace(path)
        return reply

    def _key(self, question: Question) -> str:
        digest = hashlib.sha256()
        material = [self._model_name, question.stage, question.system, question.request, json.dumps(question.schema, sort_keys=True), question.effort]
        for part in material:
            digest.update(part.encode("utf-8"))
            digest.update(b"\x00")
        if question.frames_directory is not None:
            for name in question.frames:
                digest.update(name.encode("utf-8"))
                digest.update(hashlib.sha256((question.frames_directory / name).read_bytes()).digest())
        return digest.hexdigest()[:32]
