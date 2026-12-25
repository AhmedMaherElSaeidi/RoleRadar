import re

from bs4 import BeautifulSoup

_BLOCKS = ["p", "div", "ul", "ol", "tr", "table", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6"]


def clean(text: str | None) -> str:
    """Collapses all whitespace runs into single spaces."""
    return " ".join((text or "").split())


def html_to_text(html: str | None) -> str:
    """HTML description -> readable plain text with line breaks and "- " bullets."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert(0, "- ")
        li.append("\n")
    for tag in soup.find_all(_BLOCKS):
        tag.append("\n")
    text = soup.get_text("").replace("\xa0", " ")

    out: list[str] = []
    blank = False
    for line in (re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()):
        if line:
            out.append(line)
            blank = False
        elif out and not blank:
            out.append("")
            blank = True
    return "\n".join(out).strip()
