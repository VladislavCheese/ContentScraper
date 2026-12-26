from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

LANGUAGES = ("ru", "en")


class InterviewKind(StrEnum):
    TECHNICAL = "technical"
    DESIGN = "design"
    BEHAVIOURAL = "behavioural"
    RECRUITER = "recruiter"
    MIXED = "mixed"


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: InterviewKind
    language: str
    topics: tuple[str, ...]
    subtopic: str | None
    questions: int | None = Field(gt=0)
    minutes: int | None = Field(gt=0)

    @model_validator(mode="after")
    def _one_length_and_a_known_language(self) -> "Plan":
        if (self.questions is None) == (self.minutes is None):
            raise ValueError("an interview is as long as a number of questions or a number of minutes, one of the two")
        if self.language not in LANGUAGES:
            raise ValueError(f"interview language {self.language!r}, expected one of {', '.join(LANGUAGES)}")
        if self.subtopic is not None and len(self.topics) != 1:
            raise ValueError("a subtopic narrows exactly one topic")
        return self
