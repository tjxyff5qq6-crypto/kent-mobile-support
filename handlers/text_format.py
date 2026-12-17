import html
import re
from urllib.parse import urlsplit


_URL_RE = re.compile(r"""https?://[^\\s<>\\"']+""", re.IGNORECASE)
_TRAILING_PUNCTUATION = ".,!?;:)]}»"


def format_html_links(value: str) -> str:
    """Escape user text and turn only valid HTTP(S) URLs into safe HTML links."""
    text = str(value or "")
    result = []
    cursor = 0
    for match in _URL_RE.finditer(text):
        raw_url = match.group(0)
        url = raw_url.rstrip(_TRAILING_PUNCTUATION)
        suffix = raw_url[len(url):]
        parsed = urlsplit(url)
        if not parsed.hostname:
            continue
        result.append(html.escape(text[cursor:match.start()]))
        safe_url = html.escape(url, quote=True)
        result.append(f'<a href="{safe_url}">{html.escape(url)}</a>')
        result.append(html.escape(suffix))
        cursor = match.end()
    result.append(html.escape(text[cursor:]))
    return "".join(result)
