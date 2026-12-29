import shutil
import subprocess
import tempfile
from pathlib import Path

from content_scraper.interview.taskroom import RenderFailed
from content_scraper.tasks.files import DRAWIO_APP, RENDER_TIMEOUT_SECONDS


def render_page(drawing: Path, page: int, picture: Path) -> None:
    if not DRAWIO_APP.exists():
        raise RenderFailed(f"Draw.io не установлен в {DRAWIO_APP.parents[2]}")
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / drawing.name
        exported = Path(scratch) / "page.png"
        shutil.copyfile(drawing, copy)
        try:
            finished = subprocess.run(
                [str(DRAWIO_APP), "-x", "-f", "png", "-p", str(page), "-o", str(exported), str(copy)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=RENDER_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RenderFailed(f"Draw.io не ответил за {RENDER_TIMEOUT_SECONDS} с") from error
        if finished.returncode != 0 or not exported.exists() or exported.stat().st_size == 0:
            raise RenderFailed("Draw.io не выгрузил страницу")
        shutil.copyfile(exported, picture)
