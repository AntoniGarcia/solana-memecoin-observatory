"""Fuentes no confiables: solo texto, sin ejecutar HTML, DTD ni enlaces recibidos."""

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..wallets.decode import valid_address

ADDRESS = r"[1-9A-HJ-NP-Za-km-z]{32,44}"
CONTRACT = re.compile(
    r"(?:\b(?:CA|contract(?: address)?|mint|contrato)\s*[:=]\s*|"
    r"https://solscan\.io/token/)(" + ADDRESS + r")(?![1-9A-HJ-NP-Za-km-z])",
    re.IGNORECASE,
)


def plain(value):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value))).strip()


def safe_link(value):
    try:
        parts = urlsplit(value)
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username:
            return ""
        return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    except ValueError:
        return ""


def published(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None
    return date.replace(tzinfo=UTC).timestamp() if date.tzinfo is None else date.timestamp()


def parse_feed(body: bytes, source: str, observed: float) -> list[dict]:
    # UTF-8 only; rejects UTF-16 obfuscation of declarations as well.
    text = body.decode("utf-8-sig")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper() or "\x00" in text:
        raise ValueError("XML con declaraciones no permitido")
    root = ET.fromstring(text)  # noqa: S314 -- DTD/entities rejected; response bounded
    if root.tag.rsplit("}", 1)[-1] not in {"rss", "feed", "RDF"}:
        raise ValueError("la respuesta no es un feed")
    output = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in {"item", "entry"}:
            continue
        fields = {child.tag.rsplit("}", 1)[-1]: "".join(child.itertext()) for child in node}
        link = fields.get("link", "")
        for child in node:
            if (
                child.tag.rsplit("}", 1)[-1] == "link"
                and child.get("rel", "alternate") == "alternate"
            ):
                link = child.get("href") or link
        title = plain(fields.get("title", ""))[:400]
        description = fields.get("description", fields.get("summary", fields.get("content", "")))
        content = html.unescape(title + " " + description)
        contracts = sorted({m for m in CONTRACT.findall(content) if valid_address(m)})
        mint = contracts[0] if len(contracts) == 1 else None
        link = safe_link(link)
        if not title or not link:
            continue
        promotion = bool(
            re.search(
                r"\b(sponsored|advertorial|press release|patrocinado)\b",
                content + " " + fields.get("category", ""),
                re.I,
            )
        )
        output.append(
            {
                "source": source,
                "source_kind": "editorial_rss",
                "external_id": fields.get("guid", fields.get("id", link)),
                "url": link,
                "title": title,
                "summary": plain(description)[:500],
                "published_at": published(
                    fields.get("pubDate", fields.get("published", fields.get("updated", "")))
                ),
                "observed_at": observed,
                "mint": mint,
                "promotion": promotion,
                "link_status": "explicit_contract" if mint else "unconfirmed",
                "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
            }
        )
        if len(output) >= 100:
            break
    return output


def parse_official_page(body: bytes, observed: float) -> list[dict]:
    """Solo enlaces de anuncios oficiales. Sin fecha o contrato inferidos del nombre."""
    from html.parser import HTMLParser

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.href, self.label, self.rows = None, [], []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.href, self.label = dict(attrs).get("href"), []

        def handle_data(self, data):
            if self.href:
                self.label.append(data)

        def handle_endtag(self, tag):
            if tag == "a" and self.href:
                link = urljoin("https://solana.com", self.href)
                parts = urlsplit(link)
                if (
                    parts.hostname == "solana.com"
                    and parts.path.startswith("/news/")
                    and self.label
                ):
                    self.rows.append((link, plain(" ".join(self.label))[:400]))
                self.href = None

    parser = Links()
    parser.feed(body.decode("utf-8"))
    return [
        {
            "source": "solana_official",
            "source_kind": "official_announcement",
            "external_id": link,
            "url": link,
            "title": title,
            "summary": "",
            "published_at": None,
            "observed_at": observed,
            "mint": None,
            "link_status": "unconfirmed",
            "promotion": False,
        }
        for link, title in dict(parser.rows).items()
    ][:100]
