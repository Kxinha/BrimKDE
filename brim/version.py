"""Version and release repository shared by the builders and updater."""

__version__ = "1.2.1"

APP_ID = "io.github.gabrielmf1998.brim"
APP_NAME = "Brim"

GITHUB_REPO = "Kxinha/BrimKDE"
GITLAB_REPO = "kxinha/brim"
GITHUB_API = "https://api.github.com"


def version_tuple(text: str) -> tuple:
    """Turn 1.2.3 or v1.2.3 into something comparable, ignoring junk."""
    cleaned = (text or "").strip().lstrip("vV").split("-")[0].split("+")[0]
    parts = []
    for chunk in cleaned.split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def is_newer(candidate: str, current: str = __version__) -> bool:
    return version_tuple(candidate) > version_tuple(current)
