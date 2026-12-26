from pathlib import Path

from content_scraper.interview.records import CardResult, Grade, KeyPointResult
from content_scraper.interview.storage import DATABASE_FILE, card_results

INTERVIEW_DIRECTORY = "interview"


def database_path(data_dir: Path) -> Path:
    return data_dir / INTERVIEW_DIRECTORY / DATABASE_FILE


__all__ = ["CardResult", "Grade", "KeyPointResult", "card_results", "database_path"]
