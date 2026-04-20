from __future__ import annotations

from glean.api_client import models


def build_document_specs(hits: list[dict[str, str]]) -> list[models.DocumentSpecUnion]:
    specs: list[models.DocumentSpecUnion] = []
    seen: set[str] = set()
    for hit in hits:
        doc_id = hit.get("doc_id") or ""
        url = hit.get("url") or ""
        key = doc_id or url
        if not key or key in seen:
            continue
        seen.add(key)
        if doc_id:
            specs.append(models.DocumentSpec2(id=doc_id))
        else:
            specs.append(models.DocumentSpec1(url=url))
    return specs


def _append_citation(
    citations: list[dict[str, str]],
    cite_index: dict[str, int],
    *,
    title: str,
    url: str,
    doc_id: str,
    tracking_token: str,
) -> int:
    key = doc_id or url or title
    if key in cite_index:
        return cite_index[key]
    number = len(citations) + 1
    cite_index[key] = number
    citations.append(
        {
            "number": str(number),
            "title": title or "(untitled)",
            "url": url or "",
            "doc_id": doc_id or "",
            "tracking_token": tracking_token or "",
        }
    )
    return number


def render_answer_with_citations(
    response: models.ChatResponse,
    include_footer: bool = True,
) -> tuple[str, list[dict[str, str]]]:
    citations: list[dict[str, str]] = []
    cite_index: dict[str, int] = {}
    parts: list[str] = []

    for msg in response.messages or []:
        if msg.author == models.Author.USER:
            continue
        if msg.message_type != models.MessageType.CONTENT:
            continue
        for frag in msg.fragments or []:
            if frag.text:
                parts.append(frag.text)
                continue
            cite = frag.citation
            if cite is not None:
                doc = cite.source_document
                file = cite.source_file
                title = (
                    (doc.title if doc else None)
                    or (file.name if file else None)
                    or "(untitled)"
                )
                number = _append_citation(
                    citations,
                    cite_index,
                    title=title,
                    url=(doc.url if doc else "") or "",
                    doc_id=(doc.id if doc else "") or "",
                    tracking_token=cite.tracking_token or "",
                )
                parts.append(f"[{number}]")
                continue
            for sr in frag.structured_results or []:
                doc = getattr(sr, "document", None)
                if doc is None:
                    continue
                _append_citation(
                    citations,
                    cite_index,
                    title=doc.title or "",
                    url=doc.url or "",
                    doc_id=doc.id or "",
                    tracking_token=getattr(sr, "tracking_token", "") or "",
                )

    if not citations:
        for msg in response.messages or []:
            if msg.author == models.Author.USER:
                continue
            if msg.message_type != models.MessageType.UPDATE:
                continue
            for frag in msg.fragments or []:
                for sr in frag.structured_results or []:
                    doc = getattr(sr, "document", None)
                    if doc is None:
                        continue
                    _append_citation(
                        citations,
                        cite_index,
                        title=doc.title or "",
                        url=doc.url or "",
                        doc_id=doc.id or "",
                        tracking_token=getattr(sr, "tracking_token", "") or "",
                    )

    body = "".join(parts).strip()
    if not citations or not include_footer:
        return body, citations
    footer_lines = ["", "Sources:"]
    for c in citations:
        line = f"[{c['number']}] {c['title']}"
        if c["url"]:
            line += f" — {c['url']}"
        footer_lines.append(line)
    return body.rstrip() + "\n" + "\n".join(footer_lines), citations
