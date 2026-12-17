"""Read public Earth Engine documentation without using Earth Engine credentials."""

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from html.parser import HTMLParser
import re
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.app.models.workbench import KnowledgeSource


BASE = "https://developers.google.com/earth-engine/"
GUIDES = "manage_assets, access_control, auth, apps, access, usage, playground, scale, projections, ic_filtering, reducers_image_collection, best_practices"
_PREFIX = {"guide": "guides/", "api": "apidocs/", "dataset": "datasets/catalog/", "catalog": "datasets/catalog/"}


class ReferenceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["guide", "api", "dataset", "catalog"]
    key: str = Field(min_length=2, max_length=120,
                     pattern=r"^[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*$")

    @property
    def url(self) -> str:
        if self.kind == "dataset":
            key = self.key.replace("/", "_")
        elif self.kind == "api":
            key = self.key.replace(".", "-").lower()
        else:
            key = self.key
        return BASE + _PREFIX[self.kind] + key + "?hl=en"


class Article(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.hidden: str | None = None
        self.heading = False
        self.title: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.inside = True
        if self.inside and not self.hidden:
            if tag in {"script", "style", "nav", "svg"}:
                self.hidden = tag
            elif tag == "h1":
                self.heading = True
            elif tag in {"p", "h2", "h3", "h4", "li", "tr", "br", "pre"}:
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden == tag:
            self.hidden = None
        if tag == "h1":
            self.heading = False
        if tag == "article":
            self.inside = False

    def handle_data(self, data):
        if self.inside and not self.hidden:
            clean = " ".join(data.split())
            if clean:
                self.parts.append(clean + " ")
                if self.heading:
                    self.title.append(clean)


@lru_cache(maxsize=64)
def _document(url: str, _window: int) -> tuple[str, str]:
    # The URL is built from a typed key and a fixed public host. Do not follow redirects.
    with httpx.stream("GET", url, timeout=8.0) as response:
        response.raise_for_status()
        chunks = bytearray()
        for chunk in response.iter_bytes():
            chunks.extend(chunk)
            if len(chunks) >= 900_000:
                break
    article = Article()
    article.feed(bytes(chunks).decode("utf-8", errors="replace"))
    text = "\n".join(line.strip() for line in "".join(article.parts).splitlines() if line.strip())
    if not article.title or len(text) < 180:
        raise ValueError("No public documentation content")
    title = " ".join(article.title).split(" Stay organized with collections", maxsplit=1)[0]
    return title, text


def _excerpt(text: str, query: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    terms = set(re.findall(r"[a-z0-9_]{3,}", query.casefold()))
    paragraphs = text.splitlines()
    # Retain the opening summary and include nearby lines for matching API or dataset terms.
    scores = [(len(terms.intersection(re.findall(r"[a-z0-9_]{3,}", line.casefold()))), i)
              for i, line in enumerate(paragraphs)]
    selected = set(range(min(18, len(paragraphs))))
    for score, i in sorted(scores, key=lambda item: (-item[0], item[1]))[:40]:
        if score:
            selected.update(range(max(0, i - 3), min(len(paragraphs), i + 4)))
    priority = "\n".join(paragraphs[i] for i in sorted(selected))
    if len(priority) < limit // 2:
        priority += "\n" + text
    return priority[:limit]


def read_references(requests: list[ReferenceQuery], query: str):
    urls = list(dict.fromkeys(item.url for item in requests))
    def read(url):
        try:
            title, text = _document(url, int(monotonic() // 1800))
        except (httpx.HTTPError, ValueError):
            return None
        return KnowledgeSource(title=title, url=url), _excerpt(text, query, 14_000 if len(urls) == 1 else 8_000)

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [item for item in pool.map(read, urls) if item is not None]
