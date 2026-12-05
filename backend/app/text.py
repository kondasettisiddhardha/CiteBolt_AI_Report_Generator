"""Text normalization and report helpers for CiteBolt."""

from __future__ import annotations

import re
from typing import Any

_CONTROL_OR_ZERO_WIDTH = re.compile(
    r"[\u200b\u200c\u200d\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]"
    r"|\x00-\x1f"
    r"|\x7f",
)

_NORMALIZE_SUBSTITUTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\u2010|\u2011|\u2012"), "-"),
]


def normalize_text(markdown: str) -> str:
    if not markdown:
        return ""
    lines: list[str] = []
    for line in markdown.splitlines(keepends=True):
        for pattern in (
            _LINETABLE_START,
            _LINETABLE_END,
        ):
            line = pattern.sub("", line)
        lines.append(line)
    text = "".join(lines)

    text = _CONTROL_OR_ZERO_WIDTH.sub("", text)
    text = text.replace("\u00a0", " ")
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("【", "[").replace("】", "]")

    for pattern, replacement in _NORMALIZE_SUBSTITUTIONS:
        text = pattern.sub(replacement, text)

    text = text.replace("\u2010", "-").replace("\u2011", "-").replace("\u2012", "-")

    _EM_START = re.compile(r"^(\u2014|\u2013|\u2012)")
    _EM_END = re.compile(r"(\u2014|\u2013|\u2012)$")
    text = _EM_START.sub("-", text, count=1)
    text = _EM_END.sub("-", text, count=1)

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


def clean_heading_title(raw: str) -> str:
    """Clean a section heading without stripping leading words like 'Summary' or 'Overview'."""
    value = normalize_text(raw or "")
    value = value.strip().strip("#").strip().strip('"').strip("'").strip()
    value = value.rstrip(".")
    return value or "Section"


def is_college_template_report(
    report_type: str = "",
    topic: str = "",
    markdown: str = "",
) -> bool:
    """Return True only when the run actually uses the college/template report format."""
    rt = (report_type or "").strip().lower()
    if rt in ("college", "template"):
        return True
    low_topic = (topic or "").lower()
    if "college project report" in low_topic:
        return True
    if markdown and re.search(r"(?:^|\n)##\s+(?:title page|certificate)\b", markdown, re.IGNORECASE):
        return True
    return False


def clean_title(raw: str, fallback_topic: str = "", *, strip_imperative: bool = True) -> str:
    value = normalize_text(raw or "")
    value = value.strip().strip("#").strip().strip('"').strip("'").strip()
    value = value.rstrip(".")

    if strip_imperative:
        stripped = _IMPERATIVE_PREFIXES.sub("", value).strip(" :.-\t")
        if stripped and stripped.lower() != value.lower():
            value = stripped

    if len(value.split()) > 16:
        value = " ".join(value.split()[:16]).rstrip(",;:")

    lowered = value.lower()
    if not value or lowered.startswith(("here is", "here's", "report:", "title:")):
        value = normalize_text(fallback_topic).strip().rstrip(".")
        if strip_imperative:
            stripped = _IMPERATIVE_PREFIXES.sub("", value).strip(" :.-\t")
            if stripped:
                value = stripped

    if not value:
        value = "Report"

    if value.isupper() or value.islower():
        value = " ".join(
            word.capitalize() if word.islower() else word for word in value.split()
        )
    return value.rstrip(".")


def smart_title(text: str) -> str:
    """Title case text while preserving uppercase acronyms (AI & ML, IEEE, etc.), camelCase brand names, and lowercase minor words."""
    if not text:
        return ""
    minor = {"and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "so", "the", "to", "up", "yet", "via", "with", "&"}
    known_acronyms = {
        "AI", "ML", "DL", "NLP", "LLM", "LLMS", "API", "APIS", "UI", "UX", "IIT", "NIT",
        "MIT", "IEEE", "ACM", "ISO", "IEC", "REST", "HTTP", "HTTPS", "JSON", "SQL", "NOSQL",
        "DB", "DBMS", "OS", "CPU", "GPU", "TPU", "RAM", "ROM", "IOT", "AWS", "GCP", "PRN",
        "BE", "BTECH", "MTECH", "B.E.", "B.TECH", "M.TECH", "PHD", "PH.D.", "MCA", "BCA",
        "SRS", "HLD", "LLD", "SSE", "CI", "CD", "CI/CD", "ERP", "CRM", "IT", "CS", "CSE"
    }
    tokens = re.split(r"(\s+|[/\-_&()])", text)
    result = []
    word_idx = 0
    non_space_count = sum(1 for t in tokens if t.strip() and not re.match(r"^[/\\-_&()]+$", t))
    for token in tokens:
        stripped = token.strip()
        if not stripped or re.match(r"^[/\\-_&()]+$", stripped):
            result.append(token)
            continue
        clean_token = re.sub(r"[^\w]", "", stripped)
        upper_clean = clean_token.upper()
        if upper_clean in known_acronyms or (clean_token.isupper() and 2 <= len(clean_token) <= 5):
            result.append(token.upper() if token.isalpha() else token)
        elif any(c.isupper() for c in clean_token[1:]) and any(c.islower() for c in clean_token):
            # Preserve camelCase / PascalCase brand names (e.g. CiteBolt, FastAPI, LangGraph)
            result.append(stripped)
        elif word_idx > 0 and word_idx < non_space_count - 1 and stripped.lower() in minor:
            result.append(stripped.lower())
        else:
            result.append(stripped.capitalize())
        word_idx += 1
    return "".join(result)


def strip_heading_numbering(markdown: str) -> str:
    """Strip leading numbers like '1. ', '2) ', '3.1 ' from ## and ### headings."""
    def clean_line(match: re.Match[str]) -> str:
        hashes = match.group(1)
        rest = match.group(2)
        cleaned_rest = re.sub(r"^(?:\d+(?:\.\d+)*[\.\-\)]\s*)+", "", rest).strip()
        return f"{hashes} {cleaned_rest}"

    return re.sub(r"^(#{2,4})\s+(.+)$", clean_line, markdown, flags=re.MULTILINE)


def prepare_report(
    report_markdown: str,
    sources: list[dict[str, Any]] | None = None,
    topic: str = "",
    report_type: str = "auto",
) -> tuple[str, str]:
    normalized = normalise_citation_markers(normalize_text(report_markdown or ""))
    if not normalized:
        title = clean_title("", fallback_topic=topic)
        return title, ""
    is_template = is_college_template_report(report_type, topic, normalized)
    if not is_template:
        normalized = strip_bracketed_meta_notes(normalized, is_college=False)
    if sources is not None:
        normalized = validate_citations(normalized, sources)
    if not is_template:
        normalized = strip_heading_numbering(normalized)

    lines = normalized.splitlines()
    raw_title = ""
    title_idx = -1

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# ") or re.match(r"^#\s+", stripped):
            raw_title = re.sub(r"^#\s+", "", stripped)
            title_idx = idx
            break
        break

    if title_idx != -1:
        remaining = lines[:title_idx] + lines[title_idx + 1 :]
        cleaned_markdown = "\n".join(remaining).strip()
    else:
        cleaned_markdown = normalized.strip()

    title = clean_title(raw_title, fallback_topic=topic)
    return title, cleaned_markdown


def _is_uploaded_source(src: dict[str, Any]) -> bool:
    return bool(
        src.get("is_uploaded")
        or src.get("uploaded_by_user")
        or str(src.get("domain") or "").strip().lower() == "uploaded by user"
    )


def _clean_uploaded_title(raw_title: str, filename: str = "") -> str:
    candidate = str(filename or raw_title or "Uploaded document").strip()
    candidate = re.sub(
        r"\s*(?:[\u2014\u2013\-]\s*)?\(?uploaded by user\)?\s*$",
        "",
        candidate,
        flags=re.IGNORECASE,
    ).strip()
    return normalize_text(candidate) or "Uploaded document"


def _normalise_sources_list(
    sources: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    uploaded: list[dict[str, Any]] = []
    web: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for position, src in enumerate(sources or [], start=1):
        if not isinstance(src, dict):
            continue
        url = str(src.get("url") or "").strip()
        is_up = _is_uploaded_source(src)
        raw_title = str(src.get("title") or src.get("filename") or url or "Untitled source").strip()
        title = _clean_uploaded_title(raw_title, str(src.get("filename") or "")) if is_up else raw_title
        try:
            orig_id = int(src.get("id") or src.get("number") or src.get("index") or src.get("source_index") or position)
        except (TypeError, ValueError):
            orig_id = position
        if is_up:
            key = f"uploaded:{str(src.get('filename') or title).lower()}"
        else:
            key = url.lower().rstrip("/") or title.lower()
        if key in seen:
            seen[key]["orig_ids"].append(orig_id)
            continue
        entry = {**src, "title": title, "url": "" if is_up else url, "orig_ids": [orig_id]}
        if is_up:
            entry["is_uploaded"] = True
            entry["uploaded_by_user"] = True
            entry["filename"] = _clean_uploaded_title(title, str(src.get("filename") or ""))
            entry["domain"] = "uploaded by user"
            entry["description"] = ""
            uploaded.append(entry)
        else:
            entry["description"] = source_description(entry)
            web.append(entry)
        seen[key] = entry
    cleaned = uploaded + web
    for new_id, entry in enumerate(cleaned, start=1):
        entry["id"] = new_id
        entry["number"] = new_id
    return cleaned


_HEADING_LINE = re.compile(r"^(#{2,3})\s+(.+?)(?:\s*\{#([\w-]+)\})?\s*$")
_WORD_TOKENS = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’-]*")


def word_count(text: str) -> int:
    if not text:
        return 0
    body = strip_sources_section(text or "")
    return len(_WORD_TOKENS.findall(body))


def heading_tree(markdown: str) -> list[dict[str, Any]]:
    headings: list[dict[str, Any]] = []
    anchor_crawler: dict[str, int] = {}
    for line in (markdown or "").splitlines():
        match = _HEADING_LINE.match(line)
        if not match:
            continue
        level = match.group(1)
        if level not in ("##", "###"):
            continue
        level = 2 if level == "##" else 3
        text = normalize_text(match.group(2).strip())
        raw_id = match.group(3)
        anchor = raw_id.lower() if raw_id else slug(text)
        if anchor in anchor_crawler:
            anchor_crawler[anchor] += 1
            anchor = f"{anchor}-{anchor_crawler[anchor]}"
        else:
            anchor_crawler[anchor] = 0
        headings.append({"level": level, "text": text, "id": anchor})
    return headings


_CITATION_PATTERN = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\]")
_DAGGER_CITATION_PATTERN = re.compile(r"[\[【]\s*(\d{1,4})\s*[†\u2020\u2021][^\]】\n]*[\]】]")
_ABBREV_PLACEHOLDER_RE = re.compile(
    r"\b(?:Fig|Figs|Tab|Table|Eq|Sec|Ch|No|Vol|pp|p|Ref|Dr|Mr|Mrs|Ms|Prof|Sr|Jr|vs|etc|al|e\.g|i\.e)\.",
    re.IGNORECASE,
)

_NUM_WITH_UNIT_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:"
    r"%|percent\b|"
    r"(?:°\s*[CFK]|degrees?\s+[CFK]|deg\s*[CFK])\b|"
    r"(?:k|M|G|T|m|u|µ|n)?(?:W|Wh|kWh|MWh|GWh|V|mV|kV|A|mA|Hz|kHz|MHz|GHz|J|kJ|MJ|eV|Pa|kPa|MPa|GPa|mm|cm|km|nm|µm|um|kg|mg|ms|µs|us|hrs?|hours?|days?|weeks?|months?|years?)\b"
    r")"
    r"|\$\s*\d+(?:[.,]\d+)?(?:\s*/\s*[A-Za-z]+)?",
    re.IGNORECASE,
)

_NUM_GENERIC_TERMS = {
    "about", "above", "across", "after", "against", "also", "although", "among", "around",
    "based", "because", "before", "below", "between", "both", "called", "cell", "cells",
    "could", "data", "device", "devices", "does", "during", "each", "either", "energy",
    "even", "every", "find", "first", "found", "from", "general", "have", "here", "high",
    "however", "into", "large", "larger", "level", "levels", "made", "make", "many",
    "mean", "modern", "module", "modules", "more", "most", "much", "near", "need",
    "only", "other", "over", "panel", "panels", "power", "present", "rate", "rates",
    "roughly", "same", "second", "several", "should", "show", "shown", "shows", "since",
    "solar", "some", "standard", "still", "such", "study", "studies", "system", "systems",
    "than", "that", "their", "them", "then", "there", "these", "they", "this", "those",
    "though", "through", "time", "typically", "under", "unit", "units", "until", "used",
    "using", "usually", "value", "values", "very", "well", "were", "what", "when",
    "where", "which", "while", "with", "within", "without", "work", "works", "would",
}

_ANAPHORIC_OPENERS_RE = re.compile(r"^(?:This|These|Such|That|It|They)\b")
_ANAPHORIC_DOC_EXEMPT_RE = re.compile(
    r"^(?:This\s+(?:essay|article|poem|report|document|study|section|chapter|overview|analysis)|"
    r"It\s+is\s+(?:important|worth|notable|clear|possible|evident|common|essential)\s+(?:to|that))\b",
    re.IGNORECASE,
)
_ANAPHORIC_DEMONSTRATIVE_CLAUSE_RE = re.compile(
    r"^[^.!?,;]{0,65}\b(?:this|these|such)\s+([A-Za-z][A-Za-z-]+)\b",
    re.IGNORECASE,
)
_ANAPHORIC_GENERIC_NOUNS = {
    "section", "chapter", "report", "essay", "article", "document", "study",
    "case", "point", "way", "time", "year", "period", "stage",
}
_ANAPHORIC_VERB_FOLLOWERS = {
    "is", "are", "was", "were", "has", "have", "had", "can", "could", "will",
    "would", "may", "might", "must", "shall", "should", "does", "did", "helps",
    "makes", "allows", "enables", "causes", "leads", "means", "shows",
    "reduces", "increases", "creates", "forms", "produces", "keeps", "occurs",
}
_META_NOTE_BRACKET_RE = re.compile(r"\[([^\]\[\n]{1,140})\](?![\(:])")


def _stem_sig_term(word: str) -> str:
    w = word.lower().strip("-'")
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 5:
        w = w[:-3] + "y"
    elif w.endswith("ing") and len(w) > 5:
        w = w[:-3]
    elif w.endswith("ed") and len(w) > 5:
        w = w[:-2]
    elif w.endswith("es") and len(w) > 5:
        w = w[:-2]
    elif w.endswith("s") and len(w) > 4:
        w = w[:-1]
    if w.endswith("e") and len(w) > 5:
        w = w[:-1]
    return w


def strip_bracketed_meta_notes(markdown: str, *, is_college: bool = False) -> str:
    """In normal mode, strip bracketed editorial meta-notes like '[implicit ...]', '[citation needed]', '[source]', '[n/a]'."""
    if not markdown or is_college:
        return markdown or ""

    out_lines: list[str] = []
    in_code = False

    def _clean_line_brackets(line: str) -> str:
        # Preserve inline code spans (`...`)
        code_spans: list[str] = []

        def _hold_code(m: re.Match[str]) -> str:
            idx = len(code_spans)
            code_spans.append(m.group(0))
            return f"@@CODE{idx}@@"

        protected = re.sub(r"`[^`\n]+`", _hold_code, line)

        def _repl_bracket(m: re.Match[str]) -> str:
            inner = m.group(1).strip()
            # Keep markdown task checkboxes
            if inner in ("", "x", "X") and re.match(r"^\s*[-*+]\s+\[[ xX]?\]", line):
                return m.group(0)
            # Keep numeric citations [1], [1, 2], [1; 2]
            if re.match(r"^\d+(?:\s*[,;]\s*\d+)*$", inner):
                return m.group(0)
            # Keep image alt markers ![alt](url) handled by lookbehind check
            if m.start() > 0 and protected[m.start() - 1] == "!":
                return m.group(0)
            # Strip any alphabetic editorial/meta-note inside brackets
            if re.search(r"[A-Za-z]", inner):
                return ""
            return m.group(0)

        cleaned = _META_NOTE_BRACKET_RE.sub(_repl_bracket, protected)
        cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned)
        cleaned = re.sub(r" {2,}", " ", cleaned).rstrip()
        for idx, code_tok in enumerate(code_spans):
            cleaned = cleaned.replace(f"@@CODE{idx}@@", code_tok)
        return cleaned

    for raw_line in markdown.splitlines():
        st = raw_line.strip()
        if st.startswith("```"):
            in_code = not in_code
            out_lines.append(raw_line)
            continue
        if in_code or re.match(r"^\[[^\]]+\]:\s*\S+", st):
            out_lines.append(raw_line)
            continue
        if not st:
            out_lines.append("")
            continue
        cleaned = _clean_line_brackets(raw_line)
        # Drop bullets left empty after stripping the sole meta-note
        if re.match(r"^\s*(?:[-*+\u2022]|\d+[.)])\s*$", cleaned):
            continue
        if cleaned.strip():
            out_lines.append(cleaned)

    res = "\n".join(out_lines)
    res = re.sub(r"\n{3,}", "\n\n", res)
    return res.strip()


def _is_dangling_anaphor(sentence: str, preceding_text: str) -> bool:
    """Return True if sentence opens with an unresolved anaphoric reference after an earlier sentence was dropped."""
    s = (sentence or "").strip()
    if not s or _ANAPHORIC_DOC_EXEMPT_RE.match(s):
        return False

    prec_low = (preceding_text or "").lower()
    prec_stems = {_stem_sig_term(w) for w in re.findall(r"[a-z]{3,}", prec_low)}

    if _ANAPHORIC_OPENERS_RE.match(s):
        # Match explicit "This/These/Such/That <noun>" when noun stem is missing from remaining preceding text
        m_np = re.match(r"^(?:This|These|Such|That)\s+([A-Za-z][A-Za-z-]+)\b", s)
        if m_np:
            noun = m_np.group(1).lower()
            if noun in _ANAPHORIC_VERB_FOLLOWERS:
                return True
            if noun in _ANAPHORIC_GENERIC_NOUNS:
                return False
            if not prec_low or _stem_sig_term(noun) not in prec_stems:
                return True
            return False
        return True

    m_clause = _ANAPHORIC_DEMONSTRATIVE_CLAUSE_RE.match(s)
    if m_clause:
        noun = m_clause.group(1).lower()
        if noun in _ANAPHORIC_GENERIC_NOUNS:
            return False
        if not prec_low or _stem_sig_term(noun) not in prec_stems:
            return True
        return False

    return False


def apply_anaphoric_followup_cleanup(
    sentences: list[str],
    keep_mask: list[bool],
    *,
    prior_kept_text: str = "",
    prev_dropped: bool = False,
) -> tuple[list[str], bool]:
    """Filter sentences and cascade-drop immediately following dangling anaphoric sentences whose antecedent was dropped."""
    kept: list[str] = []
    last_dropped = prev_dropped
    preceding = prior_kept_text

    for sent, keep in zip(sentences, keep_mask):
        if not keep:
            last_dropped = True
            continue
        if last_dropped and _is_dangling_anaphor(sent, preceding):
            last_dropped = True
            continue
        kept.append(sent)
        preceding = (preceding + " " + sent).strip() if preceding else sent
        last_dropped = False

    return kept, last_dropped


def normalise_citation_markers(text: str) -> str:
    """Normalise OpenAI-style leaked citation markers like [4†L1-L7] or 【4†L1-L7】 to [4]."""
    if not text:
        return ""
    out = _DAGGER_CITATION_PATTERN.sub(r"[\1]", text)
    out = out.replace("【", "[").replace("】", "]")
    return out


def _split_sentences_preserve(text: str) -> list[str]:
    """Split prose into sentences while preserving abbreviations and decimals."""
    if not text or not text.strip():
        return []
    protected = text
    placeholders: list[tuple[str, str]] = []

    def _mask(match: re.Match[str]) -> str:
        token = f"@@ABBR{len(placeholders)}@@"
        placeholders.append((token, match.group(0)))
        return token

    protected = _ABBREV_PLACEHOLDER_RE.sub(_mask, protected)
    # Protect initialisms like U.S. or U.K.
    protected = re.sub(r"\b(?:[A-Za-z]\.){2,}", _mask, protected)
    raw_parts = re.split(
        r"(?:(?<=[.!?])|(?<=[.!?][\"'\)\]]))\s+(?=[A-Z0-9\[\"'\(])",
        protected,
    )
    sentences: list[str] = []
    for part in raw_parts:
        restored = part
        for token, orig in placeholders:
            restored = restored.replace(token, orig)
        restored = restored.strip()
        if restored:
            sentences.append(restored)
    return sentences


def _build_id_to_source_map(sources: list[dict[str, Any]] | None) -> dict[int, dict[str, Any]]:
    mapping: dict[int, dict[str, Any]] = {}
    for idx, src in enumerate(sources or [], start=1):
        if not isinstance(src, dict):
            continue
        assigned = False
        for key in ("id", "number", "n", "source_index"):
            val = src.get(key)
            if val is not None:
                try:
                    mapping[int(val)] = src
                    assigned = True
                except (ValueError, TypeError):
                    pass
        if not assigned:
            mapping[idx] = src
        orig_ids = src.get("orig_ids")
        if isinstance(orig_ids, list):
            for oid in orig_ids:
                try:
                    mapping.setdefault(int(oid), src)
                except (ValueError, TypeError):
                    pass
    return mapping


def _valid_source_id_set(sources: list[dict[str, Any]] | None) -> set[int]:
    return set(_build_id_to_source_map(sources).keys())


def _source_has_full_text(src: dict[str, Any]) -> tuple[bool, str]:
    """Return (has_full_text, combined_text). Skip numeric term check when only a short snippet (<250 chars) is stored."""
    raw_full = str(src.get("raw_content") or src.get("full_text") or "").strip()
    content_str = str(src.get("content") or "").strip()
    body = raw_full if len(raw_full) >= len(content_str) else content_str
    has_full = bool(raw_full) or len(content_str) >= 250
    combined = f"{src.get('title') or ''} {body}".strip()
    return has_full, combined


def _numeric_sentence_matches_source(sentence: str, src: dict[str, Any]) -> bool:
    """When full retrieved text is stored, verify a numeric+unit/% sentence shares significant claim terms with src."""
    has_full, src_text = _source_has_full_text(src)
    if not has_full:
        return True
    src_low = src_text.lower()
    src_stems = {_stem_sig_term(w) for w in re.findall(r"[a-z]{3,}", src_low)}

    clean_sent = re.sub(r"\[\d+\]", " ", sentence.lower())
    claim_terms = [
        _stem_sig_term(w)
        for w in re.findall(r"[a-z]{4,}", clean_sent)
        if w not in _NUM_GENERIC_TERMS
    ]
    claim_unique = list(dict.fromkeys(claim_terms))
    if not claim_unique:
        return True

    matched_terms = sum(1 for t in claim_unique if t in src_stems)
    nums_in_sent = re.findall(r"\d+(?:\.\d+)?", clean_sent)
    matched_num = any(num in src_low for num in nums_in_sent)

    if matched_terms >= 2:
        return True
    if len(claim_unique) == 1 and matched_terms == 1:
        return True
    if matched_num and matched_terms >= 1:
        return True
    return False


def _is_general_knowledge_numeric_sentence(sentence: str) -> bool:
    """Broad qualitative/textbook facts (without % or precise threshold measurements) may survive marker removal."""
    low = sentence.lower()
    if "%" in low or re.search(r"\bpercent\b", low):
        return False
    if re.search(r"\b(?:below|under|exceed(?:s|ed)?|less\s+than|more\s+than|at\s+least)\s+\d+(?:\.\d+)?", low):
        return False
    if re.search(r"\d+\.\d+", low) and not re.search(r"\b(?:typically|roughly|approximately|about|around)\b", low):
        return False
    return bool(re.search(r"\b(?:typically|usually|generally|roughly|approximately|about|around|conventionally)\b", low))


def _clean_sentence_citations(
    sentence: str,
    valid_ids: set[int],
    id_to_source: dict[int, dict[str, Any]] | None = None,
) -> str | None:
    """Validate [n] markers in a sentence against valid_ids and source numeric support.

    - Sentences with zero citation markers are kept unchanged.
    - Invalid [n] markers (missing ID or numeric+unit mismatch against stored full text) are removed.
    - If a sentence had citation marker(s) and none remain valid, drop the sentence unless it is general knowledge.
    """
    matches = list(_CITATION_PATTERN.finditer(sentence))
    if not matches:
        return sentence

    is_numeric_unit = bool(_NUM_WITH_UNIT_RE.search(sentence))
    valid_kept = 0
    had_invalid = False
    had_numeric_mismatch = False

    def _replace_bracket(match: re.Match[str]) -> str:
        nonlocal valid_kept, had_invalid, had_numeric_mismatch
        raw_nums = [x.strip() for x in re.split(r"[,;]", match.group(1)) if x.strip()]
        kept_nums: list[int] = []
        for tok in raw_nums:
            if tok.isdigit():
                num = int(tok)
                if num in valid_ids:
                    if is_numeric_unit and id_to_source and num in id_to_source:
                        if not _numeric_sentence_matches_source(sentence, id_to_source[num]):
                            had_invalid = True
                            had_numeric_mismatch = True
                            continue
                    kept_nums.append(num)
                    valid_kept += 1
                else:
                    had_invalid = True
            else:
                had_invalid = True
        return "".join(f"[{n}]" for n in kept_nums)

    cleaned = _CITATION_PATTERN.sub(_replace_bracket, sentence)
    if valid_kept == 0 and had_invalid:
        if had_numeric_mismatch and _is_general_knowledge_numeric_sentence(cleaned):
            cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned)
            cleaned = re.sub(r" {2,}", " ", cleaned).strip()
            return cleaned if cleaned else None
        return None
    if had_invalid:
        cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned)
        cleaned = re.sub(r"([,;:])\s*([.,;:])", r"\2", cleaned)
        cleaned = re.sub(r" {2,}", " ", cleaned).strip()
        if not re.sub(r"\[\d+\]", "", cleaned).strip(" .,;:!?\"'()[]-"):
            return None
    return cleaned


def validate_citations(markdown: str, sources: list[dict[str, Any]] | None) -> str:
    """Normalise [n†...] markers to [n], verify numeric/existence support, and prune dangling anaphors."""
    if not markdown:
        return ""
    normalised = normalise_citation_markers(markdown)
    if sources is None:
        return normalised

    id_to_source = _build_id_to_source_map(sources)
    valid_ids = set(id_to_source.keys())
    lines = normalised.splitlines()
    out_lines: list[str] = []
    in_code = False
    in_sources_block = False
    prev_dropped = False
    section_kept_text = ""

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            out_lines.append(line)
            continue
        if in_code:
            out_lines.append(line)
            continue

        if re.match(r"^#{1,4}\s+(?:sources|references|bibliography|citations)\b", stripped, re.IGNORECASE):
            in_sources_block = True
            out_lines.append(line)
            continue
        if in_sources_block:
            if re.match(r"^#{1,4}\s+\S", stripped):
                in_sources_block = False
                prev_dropped = False
                section_kept_text = ""
            else:
                out_lines.append(line)
                continue

        if not stripped:
            out_lines.append("")
            continue
        if stripped.startswith("#"):
            prev_dropped = False
            section_kept_text = ""
            out_lines.append(line)
            continue
        if stripped.startswith("|") or re.match(r"^\[\d{1,4}\]\s+\S", stripped):
            out_lines.append(line)
            continue

        list_m = re.match(r"^(\s*(?:[-*+\u2022]|\d+[.)])\s+)(.*)$", line)
        if list_m:
            prefix, content = list_m.group(1), list_m.group(2).strip()
            sents = _split_sentences_preserve(content)
            cleaned_pairs = [_clean_sentence_citations(s, valid_ids, id_to_source) for s in sents]
            cand_sents = [c if c is not None else s for s, c in zip(sents, cleaned_pairs)]
            keep_mask = [c is not None for c in cleaned_pairs]
            kept_sents, prev_dropped = apply_anaphoric_followup_cleanup(
                cand_sents, keep_mask, prior_kept_text=section_kept_text, prev_dropped=prev_dropped
            )
            if kept_sents:
                joined_s = " ".join(kept_sents)
                section_kept_text = (section_kept_text + " " + joined_s).strip()
                out_lines.append(prefix + joined_s)
            continue

        sents = _split_sentences_preserve(stripped)
        if not sents:
            continue
        cleaned_pairs = [_clean_sentence_citations(s, valid_ids, id_to_source) for s in sents]
        cand_sents = [c if c is not None else s for s, c in zip(sents, cleaned_pairs)]
        keep_mask = [c is not None for c in cleaned_pairs]
        kept_sents, prev_dropped = apply_anaphoric_followup_cleanup(
            cand_sents, keep_mask, prior_kept_text=section_kept_text, prev_dropped=prev_dropped
        )
        if kept_sents:
            leading_ws = line[: len(line) - len(line.lstrip(" "))]
            joined_s = " ".join(kept_sents)
            section_kept_text = (section_kept_text + " " + joined_s).strip()
            out_lines.append(leading_ws + joined_s)

    result = "\n".join(out_lines)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def renumber_citations(markdown: str, sources: list[dict[str, Any]] | None) -> str:
    if not markdown:
        return ""
    markdown = normalise_citation_markers(markdown)
    if not sources:
        return validate_citations(markdown, sources) if sources is not None else _CITATION_PATTERN.sub("", markdown)
    markdown = validate_citations(markdown, sources)

    mapping: dict[int, int] = {}
    has_orig_ids = False
    for entry in sources:
        if isinstance(entry, dict):
            new_id = entry.get("id") or entry.get("number") or entry.get("n")
            if new_id is not None:
                try:
                    new_id_int = int(new_id)
                except (ValueError, TypeError):
                    continue
                orig_ids = entry.get("orig_ids")
                if orig_ids and isinstance(orig_ids, list):
                    has_orig_ids = True
                    for old in orig_ids:
                        try:
                            mapping[int(old)] = new_id_int
                        except (ValueError, TypeError):
                            pass
                else:
                    mapping[new_id_int] = new_id_int

    if has_orig_ids and mapping:
        def replace_mapped(match: re.Match[str]) -> str:
            olds = [int(x) for x in re.split(r"[,;]\s*", match.group(1)) if x.strip().isdigit()]
            news = sorted({mapping[o] for o in olds if o in mapping})
            return "".join(f"[{n}]" for n in news)

        return _CITATION_PATTERN.sub(replace_mapped, markdown)

    valid: set[int] = set(mapping.keys()) if mapping else set(range(1, len(sources) + 1))
    citation_order: list[int] = []
    found: set[int] = set()
    for match in re.finditer(r"\[(\d{1,3})\]", markdown):
        n = int(match.group(1))
        if n in valid and n not in found:
            citation_order.append(n)
            found.add(n)

    if not citation_order:
        return _CITATION_PATTERN.sub("", markdown)

    renumber_map: dict[int, int] = {old: i + 1 for i, old in enumerate(citation_order)}

    def replace_order(match: re.Match[str]) -> str:
        raw = match.group(1)
        if raw.isdigit():
            n = int(raw)
            return f"[{renumber_map[n]}]" if n in renumber_map else ""
        return ""

    result = re.sub(r"\[\d{1,3}\]", replace_order, markdown)
    return re.sub(r"(\d+)\s+%", r"\1%", result)


def filter_and_renumber_sources(
    markdown: str, sources: list[dict[str, Any]] | None
) -> tuple[str, list[dict[str, Any]]]:
    """Normalise [n†...] markers, validate citations, renumber 1..N with no gaps, and drop uncited web sources."""
    if not markdown:
        return markdown, sources or []

    validated_md = validate_citations(markdown, sources)
    if not sources:
        return validated_md, sources or []

    source_map: dict[int, dict[str, Any]] = {}
    for idx, s in enumerate(sources, start=1):
        sid = s.get("id") or s.get("number") or idx
        try:
            source_map[int(sid)] = s
        except (ValueError, TypeError):
            pass
        if "orig_ids" in s and isinstance(s["orig_ids"], list):
            for oid in s["orig_ids"]:
                try:
                    source_map[int(oid)] = s
                except (ValueError, TypeError):
                    pass

    cited_order: list[int] = []
    seen = set()

    # Always keep uploaded documents first (1..K), even if the writer omitted [n].
    for idx, s in enumerate(sources, start=1):
        if _is_uploaded_source(s):
            sid = s.get("id") or s.get("number") or idx
            try:
                sid_int = int(sid)
            except (ValueError, TypeError):
                sid_int = idx
            if id(s) not in seen:
                seen.add(id(s))
                cited_order.append(sid_int)

    for m in re.finditer(r"\[(\d{1,3})\]", validated_md):
        num = int(m.group(1))
        if num in source_map:
            src_obj = source_map[num]
            src_key = id(src_obj)
            if src_key not in seen:
                seen.add(src_key)
                cited_order.append(num)

    if not cited_order:
        return re.sub(r"(\d+)\s+%", r"\1%", validated_md), sources

    new_sources: list[dict[str, Any]] = []
    remapping: dict[int, int] = {}

    for new_idx, old_num in enumerate(cited_order, start=1):
        original_src = source_map[old_num]
        src_copy = dict(original_src)
        src_copy["id"] = new_idx
        src_copy["number"] = new_idx
        if _is_uploaded_source(src_copy):
            clean_name = _clean_uploaded_title(str(src_copy.get("title") or ""), str(src_copy.get("filename") or ""))
            src_copy["title"] = clean_name
            src_copy["filename"] = clean_name
            src_copy["url"] = ""
            src_copy["domain"] = "uploaded by user"
            src_copy["description"] = ""
        else:
            src_copy["description"] = source_description(src_copy)
        new_sources.append(src_copy)

        remapping[old_num] = new_idx
        if "orig_ids" in original_src and isinstance(original_src["orig_ids"], list):
            for oid in original_src["orig_ids"]:
                try:
                    remapping[int(oid)] = new_idx
                except (ValueError, TypeError):
                    pass

    def replace_citation(match: re.Match[str]) -> str:
        val = int(match.group(1))
        if val in remapping:
            return f"[{remapping[val]}]"
        return ""

    updated_md = re.sub(r"\[(\d{1,3})\]", replace_citation, validated_md)
    updated_md = re.sub(r"(\d+)\s+%", r"\1%", updated_md)
    return updated_md, new_sources


def is_formal_table(block: str) -> bool:
    if not block.strip():
        return False
    rows = [r.strip() for r in block.strip().splitlines() if r.strip().startswith("|")]
    if len(rows) < 3:
        return False
    if not _SEP_MATCH.match(rows[1].strip()):
        return False
    width = len(rows[0].strip("|").split("|"))
    return all(len(r.strip("|").split("|")) == width for r in rows)


def guarantees_table(block: str, min_columns: int = 2) -> str:
    rows = [r.strip() for r in block.strip().splitlines() if r.strip().startswith("|")]
    if not rows or len(rows) < 3:
        return ""
    if not _SEP_MATCH.match(rows[1].strip()):
        return ""
    columns = len(rows[0].strip("|").split("|"))
    if columns < min_columns:
        return ""
    for row in rows[2:]:
        if len(row.strip("|").split("|")) != columns:
            return ""
    return block


def strip_sources_section(markdown: str) -> str:
    if not markdown:
        return ""
    lines = markdown.splitlines()
    kept: list[str] = []
    dropping = False
    for line in lines:
        stripped = line.strip().lower()
        if re.match(r"^#{1,3}\s*(sources|references|bibliography|citations)\b", stripped):
            dropping = True
            continue
        if dropping and re.match(r"^#{1,3}\s+\S", line.strip()):
            dropping = False
        if not dropping:
            kept.append(line)
    return "\n".join(kept).strip()


def strip_leading_title(markdown: str) -> str:
    if not markdown:
        return ""
    lines = markdown.splitlines()
    if lines and re.match(r"^#\s+", lines[0].strip()):
        return "\n".join(lines[1:]).strip()
    return "\n".join(lines).strip()


def clean_snippet(raw: str, max_chars: int = 200) -> str:
    """Strip markdown headings/bullets/formatting from a web snippet and cut cleanly at a sentence boundary."""
    text = normalize_text(raw or "")
    if not text:
        return ""

    # Strip fenced code blocks & inline formatting
    text = re.sub(r"```[^\n]*", " ", text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"(\*\*|__)(.*?)\1", r"\2", text)
    text = re.sub(r"(?<!\w)(\*|_)(.+?)\1(?!\w)", r"\2", text)

    cleaned_lines: list[tuple[bool, str]] = []
    for raw_line in text.splitlines():
        st = raw_line.strip()
        if not st or re.match(r"^[-*_]{3,}$", st) or st.startswith("|"):
            continue
        is_heading = bool(re.match(r"^#{1,6}\s+", st))
        line = re.sub(r"^#{1,6}\s*(?:\d+(?:\.\d+)*[.)]?\s*)?", "", st)
        line = re.sub(r"^>\s*", "", line)
        line = re.sub(r"^(?:[-*+\u2022]|\d{1,3}[.)])\s+", "", line)
        line = line.strip()
        if line:
            cleaned_lines.append((is_heading, line))

    has_prose_after_heading = any(
        not is_h and re.search(r"[.!?](?:\s|[\"'\)\]]|$)", ln)
        for is_h, ln in cleaned_lines
    )
    kept_parts: list[str] = []
    for is_h, ln in cleaned_lines:
        # Skip short bare markdown heading lines (e.g. "### 1. Overview") when real sentences follow
        if is_h and has_prose_after_heading and not re.search(r"[.!?][\"'\)\]]?$", ln) and len(ln.split()) <= 10:
            continue
        kept_parts.append(ln)

    joined = " ".join(kept_parts) if kept_parts else " ".join(ln for _, ln in cleaned_lines)
    # Also strip flattened inline markdown heading/bullet artifacts ("### 1. ", ": - ", ". - ")
    joined = re.sub(r"(?:^|(?<=\s))#{1,6}\s*(?:\d+(?:\.\d+)*[.)]?\s*)?", "", joined)
    joined = re.sub(r"(?:^|(?<=[.!?:]))\s*[-*\u2022]\s+", " ", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    if not joined:
        return ""

    # Strip trailing search-engine ellipsis so truncated tails aren't treated as complete sentences
    joined = re.sub(r"\s*(?:\.\.\.|…)\s*$", "", joined).strip()
    if not joined:
        return ""

    sentences = _split_sentences_preserve(joined)
    complete_sents = [s for s in sentences if re.search(r"[.!?][\"'\)\]]?$", s)]

    chosen: list[str] = []
    for s in complete_sents:
        candidate = (" ".join(chosen + [s])).strip()
        if len(candidate) <= max_chars:
            chosen.append(s)
        else:
            break

    if chosen:
        return " ".join(chosen)

    # First sentence (or unpunctuated text) exceeds max_chars or lacks terminal punctuation
    if complete_sents and len(complete_sents[0]) <= max_chars + 40:
        # Try clean clause break inside max_chars, or fall back to word trim + ellipsis
        target = complete_sents[0]
    else:
        target = joined

    if len(target) <= max_chars:
        if target and target[-1] not in ".!?":
            # Look back for any complete sentence; otherwise ensure clean boundary
            return target
        return target

    window = target[: max_chars - 1]
    for sep in (". ", "; ", ", "):
        idx = window.rfind(sep)
        if idx >= int(max_chars * 0.45):
            piece = window[: idx + (1 if sep == ". " else 0)].strip()
            return piece if piece.endswith((".", "!", "?")) else piece + "..."
    last_space = window.rfind(" ")
    if last_space >= 40:
        return window[:last_space].rstrip(" ,;:-") + "..."
    return window.rstrip(" ,;:-") + "..."


def source_description(source: dict[str, Any], max_chars: int = 200) -> str:
    if _is_uploaded_source(source):
        return ""
    raw = str(source.get("content") or source.get("snippet") or source.get("description") or "")
    return clean_snippet(raw, max_chars=max_chars)


def domain_of(url: str) -> str:
    m = re.match(r"^https?://([^/]+)", url or "")
    return m.group(1).removeprefix("www.") if m else ""


def build_sources_markdown(sources: list[dict[str, Any]]) -> str:
    lines: list[str] = ["## Sources", ""]
    if not sources:
        lines.append("No external sources were found.")
        return "\n".join(lines) + "\n"
    for i, s in enumerate(sources, start=1):
        is_up = _is_uploaded_source(s)
        raw_title = normalize_text(str(s.get("title") or s.get("filename") or f"Source {i}"))
        url = "" if is_up else str(s.get("url") or "")
        if is_up:
            clean_name = _clean_uploaded_title(raw_title, str(s.get("filename") or ""))
            lines.append(f"{i}. **{clean_name}** (uploaded by user)")
            continue
        desc = source_description(s)
        if not url:
            label = domain_of(url)
            entry = f"{i}. **{raw_title}**"
            if label:
                entry += f" — {label}"
        else:
            entry = f"{i}. [{raw_title}]({url}) — {domain_of(url)}"
        if desc:
            entry += f": {desc}"
        lines.append(entry)
    return "\n".join(lines) + "\n"


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", normalize_text(s).lower())
    s = re.sub(r"^-|-$", "", s)
    return s or "section"


def slide_in(
    sources: list[dict[str, Any]], heading_id: str, word_count: int
) -> dict[str, Any]:
    return {
        "n": 1,
        "title": heading_id,
        "word_count": word_count,
        "source_count": len(sources),
    }


def build_source_entries(sources: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, raw in enumerate(sources or [], start=1):
        is_up = _is_uploaded_source(raw) if isinstance(raw, dict) else False
        url = "" if is_up else str(raw.get("url") or "")
        raw_title = normalize_text(str(raw.get("title") or raw.get("filename") or f"Source {idx}"))
        title = _clean_uploaded_title(raw_title, str(raw.get("filename") or "")) if is_up else raw_title
        item: dict[str, Any] = {
            "n": idx,
            "title": title,
            "url": url,
            "domain": "uploaded by user" if is_up else domain_of(url),
            "description": "" if is_up else source_description(raw),
            "is_uploaded": is_up,
        }
        item["year"] = _year_of(str(raw.get("pub_date") or raw.get("published") or ""))
        items.append(item)
    return items


def _year_of(text: str) -> str:
    m = re.search(r"\b(1\d{3}|20\d{2})\b", text)
    return m.group(1) if m else ""


_IMPERATIVE_PREFIXES = re.compile(
    r"^(?:"
    r"(?:write|generate|create|produce|build|make|draft|summarize|research|give)\s+"
    r"(?:me\s+)?(?:a|an|the)?\s*"
    r"(?:(?:report|brief|article|overview|summary|analysis)\s*(?:about|on|for|:)?\s*)?"
    r"|"
    r"(?:report|brief|article|overview|summary|analysis)\s+(?:about|on|for|:)\s*"
    r")",
    re.IGNORECASE,
)

_HEADING_START = re.compile(r"^#{2,3}\s+")
_HEADING_END = re.compile(r"[\u2014\u2013\u2012]$")
_LINETABLE_START = re.compile(r"^(\u2014|\u2013|\u2012)")
_LINETABLE_END = re.compile(r"^(\u2014|\u2013|\u2012)")

_SEP_MATCH = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")
