from pathlib import PurePosixPath

SPEECH_SUFFIXES = frozenset({".mp3", ".m4a", ".aac", ".wav", ".flac", ".aiff", ".caf", ".mp4", ".m4v", ".mov"})
SPEECH_SUFFIXES_THE_DECODER_CANNOT_READ = frozenset(
    {".ogg", ".oga", ".opus", ".webm", ".mkv", ".avi", ".wma", ".wmv", ".amr", ".3gp", ".flv"}
)
FILE_BLOCK = "file"


def title_suffix(block: dict) -> str:
    return PurePosixPath(block["title"]).suffix.lower()


def is_attachment(block: dict) -> bool:
    if block["type"] != FILE_BLOCK:
        return False
    suffix = title_suffix(block)
    return suffix not in SPEECH_SUFFIXES and suffix not in SPEECH_SUFFIXES_THE_DECODER_CANNOT_READ
