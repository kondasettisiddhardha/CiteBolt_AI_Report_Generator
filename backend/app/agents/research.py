"""Research Agent.

Searches the web for the topic, collects 5-8 sources, and stores title, URL and
key content in the shared state. Tavily is used when a key is present; otherwise
the agent falls back to DuckDuckGo. Every search is retried before giving up.
"""

import logging
import re
import time
from collections import Counter
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import BACKOFF, RETRIES, TARGET_SOURCE_COUNT, TAVILY_API_KEY

logger = logging.getLogger(__name__)

TAVILY_URL = "https://api.tavily.com/search"

# Snippet length kept per source. Long enough to analyse, short enough to stay
# well inside the model's context window for six sources.
SNIPPET_CHARS = 1200


def _tavily_search(topic: str, limit: int) -> list[dict[str, str]]:
    """Query Tavily and normalise the response into source dicts."""
    response = httpx.post(
        TAVILY_URL,
        json={
            "api_key": TAVILY_API_KEY,
            "query": topic,
            "search_depth": "advanced",
            "max_results": limit,
            "include_answer": False,
            "include_raw_content": False,
        },
        timeout=30.0,
    )
    response.raise_for_status()
    payload = response.json()
    return [
        {
            "title": str(item.get("title") or "Untitled source"),
            "url": str(item.get("url") or ""),
            "content": str(item.get("content") or ""),
        }
        for item in payload.get("results", [])
    ]


def _duckduckgo_search(topic: str, limit: int) -> list[dict[str, str]]:
    """Query DuckDuckGo (no key required) and normalise the results.

    DuckDuckGo's HTML endpoint occasionally returns nothing for larger result
    counts, so the agent asks again with smaller pages and merges what it gets.
    """
    try:
        from ddgs import DDGS
    except ImportError as exc:  # pragma: no cover - environment specific
        raise RuntimeError(
            "DuckDuckGo fallback needs the 'ddgs' package. Run: pip install -r requirements.txt"
        ) from exc

    collected: list[dict[str, str]] = []
    last_error: Exception | None = None

    for page_size in sorted({limit, min(limit, 6), TARGET_SOURCE_COUNT}, reverse=True):
        try:
            with DDGS() as ddgs:
                results = ddgs.text(topic, max_results=page_size)
        except Exception as exc:  # pragma: no cover - network
            last_error = exc
            logger.warning("DuckDuckGo page of %d failed: %s", page_size, exc)
            time.sleep(1.5)
            continue

        for item in results or []:
            collected.append(
                {
                    "title": str(item.get("title") or "Untitled source"),
                    "url": str(item.get("href") or ""),
                    "content": str(item.get("body") or ""),
                }
            )

        if len(collected) >= TARGET_SOURCE_COUNT:
            break
        time.sleep(1.0)

    if collected:
        return collected

    raise RuntimeError(
        f"DuckDuckGo returned no results ({last_error})" if last_error else "DuckDuckGo returned no results"
    )


def _collect_sources(topic: str) -> list[dict[str, str]]:
    """Search with Tavily, then DuckDuckGo, retrying each provider."""
    providers = []
    if TAVILY_API_KEY:
        providers.append(("Tavily", _tavily_search))
    providers.append(("DuckDuckGo", _duckduckgo_search))

    last_error: Exception | None = None
    for name, provider in providers:
        for attempt in range(1, RETRIES + 1):
            try:
                sources = provider(topic, TARGET_SOURCE_COUNT + 5)
                sources = _dedupe(sources)
                if sources:
                    sources = _verify_sources(sources)
                    sources = deprioritise_social_video_sources(sources)
                    logger.info("Research Agent collected %d sources via %s", len(sources), name)
                    return sources[: TARGET_SOURCE_COUNT + 3]
                raise RuntimeError("search returned no results")
            except Exception as exc:  # pragma: no cover - network
                last_error = exc
                logger.warning("%s attempt %d failed: %s", name, attempt, exc)
                if attempt < RETRIES:
                    time.sleep(BACKOFF * attempt)

    raise RuntimeError(f"All search providers failed: {last_error}")


def _dedupe(sources: list[dict[str, str]]) -> list[dict[str, str]]:
    """Drop blank and duplicate URLs, and keep domains diverse."""
    seen_urls: set[str] = set()
    seen_domains: dict[str, int] = {}
    kept: list[dict[str, str]] = []

    for source in sources:
        url = source.get("url", "").strip()
        if not url or url in seen_urls:
            continue

        domain = url.split("//", 1)[-1].split("/", 1)[0].lower()
        # At most two results per site so one vendor can't dominate the sources.
        if seen_domains.get(domain, 0) >= 2:
            continue

        seen_urls.add(url)
        seen_domains[domain] = seen_domains.get(domain, 0) + 1
        source["content"] = source.get("content", "").strip()[:SNIPPET_CHARS]
        kept.append(source)

    return deprioritise_social_video_sources(kept)


def _reachable(url: str) -> bool:
    """Only keep URLs that actually load. Never invent or rewrite a URL."""
    if not url.startswith(("http://", "https://")):
        return False
    headers = {"User-Agent": "Mozilla/5.0 (compatible; CiteBoltBot/1.0)"}
    for method in ("head", "get"):
        try:
            request = getattr(httpx, method)
            response = request(url, headers=headers, timeout=8.0, follow_redirects=True)
            if response.status_code == 200:
                return True
            if method == "head" and response.status_code in (403, 405, 501):
                continue
            return False
        except Exception:
            continue
    return False


def _verify_sources(sources: list[dict[str, str]]) -> list[dict[str, str]]:
    """Fetch each candidate URL and drop the ones that don't return 200."""
    verified: list[dict[str, str]] = []
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_reachable, [source["url"] for source in sources]))

    for source, ok in zip(sources, results):
        if ok:
            verified.append(source)
        else:
            logger.debug("Dropping unreachable source: %s", source["url"])

    if verified:
        return verified
    # Never leave the pipeline with nothing because of a transient network issue.
    logger.warning("No source passed verification; keeping the search results")
    return sources


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "onto", "upon", "about",
    "what", "which", "when", "where", "who", "whom", "whose", "how", "why", "are", "was",
    "were", "been", "being", "have", "has", "had", "does", "did", "doing", "will", "would",
    "could", "should", "can", "may", "might", "must", "shall", "not", "but", "nor", "yet",
    "only", "also", "very", "more", "most", "some", "many", "much", "such", "than", "then",
    "there", "their", "them", "they", "she", "her", "his", "him", "its", "our", "out",
    "all", "any", "each", "both", "few", "other", "another", "one", "two", "three",
    "essay", "personal", "article", "poem", "poetry", "memoir", "story", "paper", "report",
    "brief", "summary", "summarize", "analyse", "analyze", "analysis", "write", "draft",
    "review", "document", "uploaded", "upload", "user", "file", "pdf", "docx", "txt",
    "text", "arxiv", "survey", "study", "overview", "using", "based", "key", "findings",
    "themes", "theme", "main", "core", "literature", "research", "introduction",
}


def extract_uploaded_sources(context: str) -> list[dict[str, Any]]:
    """Parse uploaded document blocks ('--- filename ---\\n...') into source entries listed first."""
    raw = (context or "").strip()
    if not raw:
        return []

    header_re = re.compile(r"(?:^|\n)---\s+([^\n]+?)\s+---\s*\n")
    matches = list(header_re.finditer(raw))
    uploaded: list[dict[str, Any]] = []

    if not matches:
        uploaded.append(
            {
                "title": "Uploaded document",
                "filename": "uploaded_document",
                "url": "",
                "domain": "uploaded by user",
                "is_uploaded": True,
                "uploaded_by_user": True,
                "content": raw[:4000],
            }
        )
        return uploaded

    preamble = raw[: matches[0].start()].strip()
    if preamble:
        uploaded.append(
            {
                "title": "User-supplied background notes",
                "filename": "background_notes",
                "url": "",
                "domain": "uploaded by user",
                "is_uploaded": True,
                "uploaded_by_user": True,
                "content": preamble[:4000],
            }
        )

    for idx, match in enumerate(matches):
        filename = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
        body = raw[start:end].strip()
        if not body:
            continue
        clean_filename = re.sub(
            r"\s*(?:[\u2014\u2013\-]\s*)?\(?uploaded by user\)?\s*$",
            "",
            filename,
            flags=re.IGNORECASE,
        ).strip() or filename
        uploaded.append(
            {
                "title": clean_filename,
                "filename": clean_filename,
                "url": "",
                "domain": "uploaded by user",
                "is_uploaded": True,
                "uploaded_by_user": True,
                "content": body[:4000],
            }
        )
    return uploaded


_VIDEO_SOCIAL_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "facebook.com",
    "fb.com",
    "fb.watch",
    "instagram.com",
    "instagr.am",
    "x.com",
    "twitter.com",
    "reddit.com",
    "redd.it",
)


def _is_video_or_social_source(source: dict[str, Any]) -> bool:
    """Return True if a web result comes from video or social media domains."""
    if source.get("is_uploaded") or source.get("uploaded_by_user"):
        return False
    url = str(source.get("url") or "").strip().lower()
    if not url:
        return False
    host = (urlparse(url).netloc or "").split(":", 1)[0].lower()
    if not host and "://" not in url:
        host = url.split("/", 1)[0].split(":", 1)[0].lower()
    return any(host == d or host.endswith("." + d) for d in _VIDEO_SOCIAL_DOMAINS)


def deprioritise_social_video_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep video/social results only when fewer than 3 other web results exist."""
    uploaded: list[dict[str, Any]] = []
    other_web: list[dict[str, Any]] = []
    social_video: list[dict[str, Any]] = []

    for src in sources or []:
        if not isinstance(src, dict):
            continue
        if src.get("is_uploaded") or src.get("uploaded_by_user"):
            uploaded.append(src)
        elif _is_video_or_social_source(src):
            social_video.append(src)
        else:
            other_web.append(src)

    if len(other_web) >= 3:
        return uploaded + other_web
    return uploaded + other_web + social_video


def _meaningful_terms(text: str, *, min_len: int = 3, top_n: int | None = None) -> list[str]:
    words = [
        w.lower()
        for w in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", text or "")
        if len(w) >= min_len and w.lower() not in _STOPWORDS
    ]
    if top_n is None:
        return list(dict.fromkeys(words))
    counts = Counter(words)
    return [term for term, _ in counts.most_common(top_n)]


def filter_relevant_web_sources(
    sources: list[dict[str, Any]],
    topic: str,
    context: str = "",
) -> list[dict[str, Any]]:
    """Drop web results that share no meaningful terms with the topic and uploaded text."""
    topic_terms = set(_meaningful_terms(topic, min_len=3))
    # Salient terms from uploaded text (title/lead + most frequent terms)
    lead_terms = _meaningful_terms((context or "")[:1500], min_len=4, top_n=20)
    freq_terms = _meaningful_terms((context or "")[:6000], min_len=4, top_n=30)
    context_terms = set(lead_terms) | set(freq_terms)

    if not topic_terms and not context_terms:
        return []

    kept: list[dict[str, Any]] = []
    for src in sources:
        if src.get("is_uploaded") or src.get("uploaded_by_user"):
            kept.append(src)
            continue
        blob = f"{src.get('title', '')} {src.get('content', '')}".lower()
        blob_words = set(re.findall(r"[a-z][a-z'-]{2,}", blob))

        topic_hits = sum(1 for t in topic_terms if t in blob_words)
        context_hits = sum(1 for t in context_terms if t in blob_words)

        if topic_terms and context_terms:
            is_rel = (topic_hits >= 1) or (context_hits >= 2)
        elif topic_terms:
            req = 1 if len(topic_terms) <= 2 else 1
            is_rel = topic_hits >= req
        else:
            req = 1 if len(context_terms) <= 2 else 2
            is_rel = context_hits >= req

        if is_rel:
            kept.append(src)
        else:
            logger.debug("Dropped off-topic web source: %s", src.get("title", ""))

    return deprioritise_social_video_sources(kept)


def build_clean_search_query(topic: str, context: str = "") -> str:
    """Build a search query from topic and salient uploaded-text terms without forcing academic suffixes."""
    topic_terms = _meaningful_terms(topic, min_len=3)
    if len(topic_terms) >= 2:
        return topic.strip()
    ctx_terms = _meaningful_terms((context or "")[:4000], min_len=4, top_n=6)
    combined = list(dict.fromkeys(topic_terms + ctx_terms))
    return " ".join(combined[:8]) if combined else topic.strip()


def research_node(state: dict[str, Any]) -> dict[str, Any]:
    """Collect uploaded and relevant web sources and store them in shared state."""
    topic = state.get("topic", "")
    context = state.get("context", "") or ""
    if not topic:
        raise ValueError("Research Agent requires a topic")

    uploaded_sources = extract_uploaded_sources(context)
    query = build_clean_search_query(topic, context)

    web_sources: list[dict[str, Any]] = []
    try:
        raw_sources = _collect_sources(query)
        web_sources = filter_relevant_web_sources(raw_sources, topic, context)
    except Exception as exc:
        logger.warning("Web source search failed: %s", exc)
        if not uploaded_sources:
            raise

    combined_sources = uploaded_sources + web_sources
    if not web_sources:
        state["no_external_sources_found"] = True
        state["external_sources_note"] = (
            "No relevant external web sources were found; analysis is grounded in the uploaded document only."
            if uploaded_sources
            else "No relevant external sources were found."
        )

    state["sources"] = [
        {
            **source,
            "title": source.get("title") or "Untitled source",
            "url": source.get("url") or "",
            "content": source.get("content") or source.get("title") or "",
            "source_index": index,
            "id": index,
            "number": index,
        }
        for index, source in enumerate(combined_sources, start=1)
    ]
    return state
