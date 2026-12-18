"""Extract benchmark articles in DOM order. Different occurrences keep their own positions."""

import re

from bs4 import BeautifulSoup, NavigableString

_BLOCKS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "dt", "dd", "pre", "tr", "li", "figcaption"}
_SKIP = "script,style,svg,nav,footer,aside,button,picture,form,iframe,noscript,.headerlink,.toc,.breadcrumbs"


def article_blocks(html: str, selector: str, *, exclude: str = "") -> list[str]:
    root = BeautifulSoup(html, "html.parser").select_one(selector)
    if root is None:
        raise ValueError("Article root not found")
    for tag in root.select(_SKIP + ("," + exclude if exclude else "")):
        tag.decompose()
    for tag in root.find_all("br"):
        tag.replace_with("\n")
    blocks = []
    # Flush loose list/definition text around inner paragraphs without re-emitting
    # their children. Never insert spaces between syntax-highlighted inline tokens.
    def visit(node):
        pending = []

        def flush():
            if text := " ".join("".join(pending).split()):
                blocks.append(text)
            pending.clear()

        for child in node.children:
            if child.name is None:
                if node.name in _BLOCKS and type(child) is NavigableString:
                    pending.append(str(child))
            elif child.name == "tr":
                flush()
                cells = [" ".join(c.get_text().split()) for c in child.find_all(["td", "th"], recursive=False)]
                if text := " ".join(cells).strip():
                    blocks.append(text)
            elif child.name == "pre":
                flush()
                text = child.get_text().strip("\r\n")
                if text.strip():
                    blocks.append(re.sub(r"\r\n?", "\n", text))
            elif child.name in _BLOCKS or child.find(_BLOCKS):
                flush()
                visit(child)
            elif node.name in _BLOCKS:
                pending.append(child.get_text())
        flush()

    visit(root)
    if not blocks:
        raise ValueError("Empty article")
    return blocks
