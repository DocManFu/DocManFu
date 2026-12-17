"""AI-powered search features: Natural Language -> Operators and Cited Archive Q&A."""

import json
import logging
import re
from datetime import date
from uuid import UUID

from sqlalchemy import func, text
from sqlalchemy.orm import Session, selectinload

from app.core.ai_provider import _load_ai_config
from app.core.embeddings import (
    embed_texts,
    has_embedded_chunks,
    resolve_embedding_config,
    semantic_search_chunks,
)
from app.models.document import Document
from app.models.tag import Tag
from app.models.user import User

logger = logging.getLogger(__name__)

_TRANSLATE_SYSTEM_PROMPT = """\
You translate natural-language document search requests into DocManFu's Gmail-style search syntax.

Available operators (prefix with - to exclude; quote values containing spaces; use commas for OR):
- title:<text>           (document title / filename contains)
- ocr:<text>             (scanned body text contains)
- tag:<name>             (exact tag; comma-separated for OR, e.g. tag:utility,internet)
- type:<type>            (one or more of: bill, invoice, receipt, bank_statement, insurance, medical, tax, legal, correspondence, report, other)
- company:<name>         (company / sender)
- notes:<text>           (user notes contain)
- amount:<expr>          (e.g. amount:>100, amount:<50, amount:50..200, amount:123.45)
- account:<text>         (account number contains)
- filename:<text>        (original filename contains)
- is:<status>            (unpaid, overdue, paid, dismissed, bill, untagged, untyped)
- has:<field>            (notes, tags, text, type, due, amount, account)
- after:<YYYY[-MM[-DD]]> / before:<YYYY[-MM[-DD]]> / date:<YYYY[-MM[-DD]]>
- newer_than:<Nd|Nw|Nm|Ny> / older_than:<Nd|Nw|Nm|Ny>
- due_before:<date|Nd> / due_after:<date|Nd> / due:<date>
- uploaded_after:<date> / uploaded_before:<date>
- Free text words, "exact phrases", OR, and -word exclusions work alongside operators.

Rules:
- Prefer exact tags/companies from the user's known list when clearly matching.
- Use today's date (provided in the user prompt) to resolve relative phrases like "last winter", "last year", "this month".
- Return ONLY valid JSON with two keys:
  {"query": "<DocManFu query string>", "explanation": "<brief 1-sentence explanation>"}
"""

_RAG_SYSTEM_PROMPT = """\
You are a helpful document archive assistant answering questions strictly from the user's own documents.

Rules:
- Answer ONLY using facts explicitly stated in the provided document excerpts.
- Cite every factual claim with bracketed source numbers like [1] or [1][2] matching the numbered excerpts.
- If the excerpts do not contain enough information to answer, clearly say what is missing instead of guessing.
- Be concise, specific (include exact dates, dollar amounts, policy/account numbers when present), and easy to scan.
"""


def is_ai_chat_configured(
    config: dict | None = None, db: Session | None = None
) -> bool:
    if config is None:
        if db is not None:
            from app.core.settings_service import get_ai_config

            config = get_ai_config(db)
        else:
            config = _load_ai_config()
    provider = (config.get("ai_provider") or "none").strip().lower()
    if provider in ("none", ""):
        return False
    if provider != "ollama" and not (config.get("ai_api_key") or "").strip():
        return False
    return provider in ("openai", "anthropic", "nous", "ollama")


def _call_chat_llm(
    system_prompt: str,
    user_prompt: str,
    config: dict,
    json_mode: bool = False,
    max_tokens: int = 1024,
) -> str:
    """Call the configured OpenAI, Anthropic, or Ollama chat model."""
    provider = (config.get("ai_provider") or "none").strip().lower()
    if provider in ("none", ""):
        raise ValueError("AI provider is not configured")
    if provider != "ollama" and not (config.get("ai_api_key") or "").strip():
        raise ValueError(f"AI_API_KEY is not set for provider '{provider}'")

    timeout = int(config.get("ai_timeout") or 60)

    if provider == "openai":
        from openai import OpenAI

        client = OpenAI(api_key=config["ai_api_key"], timeout=timeout)
        kwargs: dict = {
            "model": config.get("ai_model") or "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        resp = client.chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""

    if provider == "ollama":
        from openai import OpenAI

        raw_base = config.get("ai_base_url") or ""
        base_url = (
            raw_base.rstrip("/") + "/v1" if raw_base else "http://localhost:11434/v1"
        )
        client = OpenAI(api_key="ollama", base_url=base_url, timeout=timeout)
        kwargs = {
            "model": config.get("ai_model") or "llama3.2",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        resp = client.chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""

    if provider == "nous":
        from app.core.ai_provider import nous_completion

        model = config.get("ai_model") or ""
        if not model:
            raise ValueError("AI_MODEL is not set. Choose a Nous Portal model")
        resp = nous_completion(
            model,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            config["ai_api_key"],
            timeout=timeout,
        )
        return resp.choices[0].message.content or ""

    if provider == "anthropic":
        from anthropic import Anthropic

        client = Anthropic(api_key=config["ai_api_key"], timeout=timeout)
        resp = client.messages.create(
            model=config.get("ai_model") or "claude-sonnet-4-5-20250929",
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
            temperature=0.1,
        )
        return resp.content[0].text

    raise ValueError(f"Unknown AI provider: {provider}")


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = [
            line for line in cleaned.split("\n") if not line.strip().startswith("```")
        ]
        cleaned = "\n".join(lines)
    return cleaned.strip()


def translate_natural_query(
    db: Session, user: User, natural_query: str, config: dict | None = None
) -> dict:
    """Translate a natural-language search string into DocManFu query operators."""
    if config is None:
        from app.core.settings_service import get_ai_config

        config = get_ai_config(db)

    # Fetch user's tags and top companies for grounded translation
    tag_q = db.query(Tag.name)
    if user.role != "admin":
        tag_q = tag_q.filter(Tag.user_id == user.id)
    tags = sorted({r[0] for r in tag_q.limit(60).all()})

    comp_col = func.trim(Document.ai_metadata["company"].astext)
    comp_q = db.query(comp_col, func.count()).filter(
        Document.deleted_at.is_(None),
        comp_col.isnot(None),
        comp_col != "",
    )
    if user.role != "admin":
        comp_q = comp_q.filter(Document.user_id == user.id)
    companies = [
        r[0]
        for r in comp_q.group_by(comp_col).order_by(func.count().desc()).limit(40).all()
    ]

    user_prompt = (
        f"Today's date: {date.today().isoformat()}\n"
        f"Known tags: {', '.join(tags) if tags else '(none)'}\n"
        f"Known companies: {', '.join(companies) if companies else '(none)'}\n\n"
        f"User request: {natural_query.strip()}"
    )

    raw = _call_chat_llm(
        _TRANSLATE_SYSTEM_PROMPT,
        user_prompt,
        config=config,
        json_mode=True,
        max_tokens=256,
    )
    data = json.loads(_strip_json_fences(raw))
    query = str(data.get("query") or "").strip()
    explanation = str(data.get("explanation") or "").strip()
    if not query:
        raise ValueError("AI returned an empty search query")
    return {"query": query, "explanation": explanation}


def _extract_keyword_excerpt(
    content_text: str | None, keywords: list[str], max_len: int = 1200
) -> tuple[int | None, str]:
    """Find the most relevant page/window in content_text for the given keywords."""
    if not content_text:
        return None, ""
    pages = content_text.split("\f")
    best_page = 1
    best_text = pages[0]
    best_hits = -1
    lower_kws = [k.lower() for k in keywords if len(k) >= 3]

    for idx, page in enumerate(pages, start=1):
        low = page.lower()
        hits = sum(low.count(k) for k in lower_kws)
        if hits > best_hits:
            best_hits = hits
            best_page = idx
            best_text = page

    cleaned = re.sub(r"\s+", " ", best_text).strip()
    if len(cleaned) <= max_len:
        return best_page, cleaned

    # Center around the first keyword hit
    low = cleaned.lower()
    pos = -1
    for k in lower_kws:
        p = low.find(k)
        if p != -1 and (pos == -1 or p < pos):
            pos = p
    if pos == -1:
        return best_page, cleaned[:max_len]
    start = max(0, pos - max_len // 3)
    return best_page, cleaned[start : start + max_len]


def ask_archive(
    db: Session,
    user: User,
    question: str,
    allowed_doc_ids: list[UUID] | None = None,
    config: dict | None = None,
) -> dict:
    """Answer a question from the user's archive with cited document excerpts."""
    if config is None:
        from app.core.settings_service import get_ai_config

        config = get_ai_config(db)

    if not is_ai_chat_configured(config):
        raise ValueError("AI provider is not configured")

    retrieved: list[dict] = []  # {document_id, page_number, excerpt}
    seen_keys: set[tuple[UUID, int | None]] = set()

    # 1. Semantic chunk retrieval if embeddings are configured & indexed
    embed_provider, embed_model, _ = resolve_embedding_config(config)
    if embed_provider != "none" and has_embedded_chunks(db, model=embed_model):
        try:
            q_vecs, used_model = embed_texts([question], config=config)
            if q_vecs:
                sem_chunks = semantic_search_chunks(
                    db,
                    query_vector=q_vecs[0],
                    model=used_model,
                    allowed_doc_ids=allowed_doc_ids,
                    user=user,
                    limit=8,
                    min_similarity=0.25,
                )
                for chunk in sem_chunks:
                    key = (chunk["document_id"], chunk["page_number"])
                    if key not in seen_keys:
                        seen_keys.add(key)
                        retrieved.append(
                            {
                                "document_id": chunk["document_id"],
                                "page_number": chunk["page_number"],
                                "excerpt": chunk["content"][:1400],
                            }
                        )
        except Exception as exc:
            logger.warning("Semantic retrieval failed during archive Q&A: %s", exc)

    # 2. Keyword FTS retrieval (supplements vector hits and serves as full fallback)
    stop_words = {
        "what",
        "when",
        "where",
        "which",
        "who",
        "how",
        "does",
        "did",
        "was",
        "were",
        "are",
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "have",
        "has",
        "about",
        "into",
        "your",
        "our",
        "much",
        "many",
    }
    raw_words = re.findall(r"[A-Za-z0-9]+", question)
    keywords = [w for w in raw_words if len(w) >= 3 and w.lower() not in stop_words]
    if not keywords:
        keywords = [w for w in raw_words if len(w) >= 2]

    if keywords:
        or_query = " OR ".join(keywords[:12])
        tsq = func.websearch_to_tsquery("english", or_query)
        doc_q = db.query(Document).filter(
            Document.deleted_at.is_(None),
            Document.search_vector.op("@@")(tsq),
        )
        if user.role != "admin":
            doc_q = doc_q.filter(Document.user_id == user.id)
        if allowed_doc_ids is not None:
            doc_q = doc_q.filter(Document.id.in_(allowed_doc_ids))
        fts_rows = (
            doc_q.add_columns(
                func.ts_rank_cd(Document.search_vector, tsq, 32).label("rk")
            )
            .order_by(text("rk DESC"))
            .limit(8)
            .all()
        )
        for doc, _rk in fts_rows:
            if len(retrieved) >= 10:
                break
            page_num, excerpt = _extract_keyword_excerpt(doc.content_text, keywords)
            meta = doc.ai_metadata or {}
            if not excerpt:
                excerpt = " | ".join(
                    p
                    for p in [
                        meta.get("summary") or "",
                        f"Amount: {meta['amount']}" if meta.get("amount") else "",
                        f"Due: {doc.bill_due_date}" if doc.bill_due_date else "",
                        doc.notes or "",
                    ]
                    if p
                )
            key = (doc.id, page_num)
            if key not in seen_keys and excerpt:
                seen_keys.add(key)
                retrieved.append(
                    {
                        "document_id": doc.id,
                        "page_number": page_num,
                        "excerpt": excerpt[:1400],
                    }
                )

    if not retrieved:
        return {
            "answer": "I couldn't find any documents in your archive matching that question.",
            "citations": [],
        }

    # Limit to top 8 excerpts so prompt stays fast and focused
    retrieved = retrieved[:8]
    doc_ids = list({r["document_id"] for r in retrieved})
    docs = (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id.in_(doc_ids))
        .all()
    )
    doc_map = {d.id: d for d in docs}

    context_blocks: list[str] = []
    citations: list[dict] = []
    for idx, item in enumerate(retrieved, start=1):
        doc = doc_map.get(item["document_id"])
        if not doc:
            continue
        meta = doc.ai_metadata or {}
        title = doc.ai_generated_name or doc.original_name
        doc_date = meta.get("date") or (
            doc.upload_date.strftime("%Y-%m-%d") if doc.upload_date else None
        )
        company = meta.get("company")
        page_label = f" (page {item['page_number']})" if item["page_number"] else ""
        header = f"[{idx}] {title}{page_label}"
        meta_bits = []
        if company:
            meta_bits.append(f"Company: {company}")
        if doc_date:
            meta_bits.append(f"Date: {doc_date}")
        if meta.get("amount"):
            meta_bits.append(f"Amount: {meta['amount']}")
        if doc.bill_due_date:
            meta_bits.append(f"Due: {doc.bill_due_date.isoformat()}")
        if meta.get("account_number"):
            meta_bits.append(f"Account: {meta['account_number']}")
        if doc.notes:
            meta_bits.append(f"Notes: {doc.notes}")
        meta_line = " | ".join(meta_bits)

        context_blocks.append(
            f"{header}\n{meta_line}\nExcerpt:\n{item['excerpt']}"
            if meta_line
            else f"{header}\nExcerpt:\n{item['excerpt']}"
        )
        citations.append(
            {
                "index": idx,
                "document_id": doc.id,
                "title": title,
                "document_date": doc_date,
                "company": company,
                "page_number": item["page_number"],
                "excerpt": item["excerpt"][:240],
            }
        )

    user_prompt = (
        f"Today's date: {date.today().isoformat()}\n\n"
        f"Question: {question.strip()}\n\n"
        "--- Document Excerpts ---\n\n" + "\n\n---\n\n".join(context_blocks)
    )
    answer = _call_chat_llm(
        _RAG_SYSTEM_PROMPT, user_prompt, config=config, json_mode=False, max_tokens=1024
    )
    return {"answer": answer.strip(), "citations": citations}
