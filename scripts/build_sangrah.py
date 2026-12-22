import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

SOURCES_FILE = Path("sources.txt")
RAW_DIR = Path("raw_stotras")
OUT_FILE = Path("dist/shri_radha_krishna_stotra_sangrah.json")

REQUEST_DELAY_SEC = 0.25
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,sa;q=0.8,hi;q=0.8",
}

NOISE_TAGS = [
    "script", "style", "noscript", "nav", "footer", "aside", "form", "iframe", "button"
]
NOISE_ID_CLASS_RE = re.compile(
    r"(^|[\s_-])(navbar|nav-menu|site-nav|sidebar|site-footer|footer|breadcrumb|"
    r"share|social|comment|advert|cookie|popup|docinfo|metadata|searchbar)([\s_-]|$)",
    re.I,
)

SKIP_URL_PATTERNS = re.compile(
    r"(mean|meaning|eng|english|iast|_ia\.|_ta\.|_te\.|_kn\.|_ml\.|_gu\.|_bn\.|_or\.|_pa\.|"
    r"translit|audio|video|mp3|\.pdf$|\.itx$|/index\.html?$|/search|/sitemap|/contact|/about|/help|/faq|/donate|/feedback|/blog|/home)",
    re.I,
)
SKIP_LINK_TEXT = re.compile(
    r"^(pdf|itx|iast|iso|meaning|english|hindi|audio|mp3|video|tamil|telugu|kannada|"
    r"malayalam|gujarati|bengali|oriya|gurmukhi|transliteration|baraha|itrans|roman|comments?|home|sitemap|search)$",
    re.I,
)

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

TOP_CUT_RE = re.compile(
    r"(?:Devanagari\s*PDF.*PRINT|\bPRINT\s*$|^Home.*ITX.*PDF|^Select script\b|^Aksharamukha\b)",
    re.I,
)

STOP_LINE_RE = re.compile(
    r"^(?:"
    r"Encoded\b|Proofread\b|Transliterated\b|Converted\b|Composed\b|Prepared\b|"
    r"%\s*Text title|%\s*File name|%\s*itxtitle|%\s*engtitle|%\s*Category|"
    r"This text is prepared by|Automated scraping|Please help to maintain|"
    r"Sanskrit Documents|Last updated on|BACK TO TOP|sanskritdocuments\.org|\$1"
    r")",
    re.I,
)

HINDI_COMMENTARY_RE = re.compile(r"^(अर्थ|भावार्थ|अनुवाद|व्याख्या|टिप्पणी|नोट)\s*[—:-]")


def devanagari_ratio(text: str) -> float:
    letters = re.findall(r"[A-Za-z\u0900-\u097F]", text)
    if not letters:
        return 0.0
    return len(DEVANAGARI_RE.findall(text)) / len(letters)


def make_fingerprint(text: str) -> str:
    dev_only = re.sub(r"[^\u0905-\u0939\u093E-\u094C]", "", text)
    return dev_only[:48]


def html_to_structured_text(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "lxml")

    for tag in soup(NOISE_TAGS):
        tag.decompose()
    for el in list(soup.find_all(True)):
        if el.name in ("html", "body", "main", "article"):
            continue
        cls_id = " ".join(el.get("class", [])) + " " + str(el.get("id", ""))
        if cls_id.strip() and NOISE_ID_CLASS_RE.search(cls_id):
            el.decompose()

    container = (
        soup.find(id=re.compile(r"^(content|stotra|text|main|sanskrit|document)$", re.I))
        or soup.find("article")
        or soup.find("main")
        or soup.body
        or soup
    )

    for br in container.find_all("br"):
        br.replace_with("\n")
    for blk_tag in container.find_all(
        ["p", "div", "pre", "blockquote", "h1", "h2", "h3", "h4", "li"]
    ):
        blk_tag.insert_before("\n\n")
        blk_tag.insert_after("\n\n")

    return container.get_text()


def parse_clean_stotra_text(raw_text: str, source: str = "") -> dict | None:
    lines = [ln.rstrip() for ln in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]

    # 1. Strip everything up to and including top script/PDF/PRINT toolbar
    start_idx = 0
    for i, ln in enumerate(lines):
        if TOP_CUT_RE.search(ln.strip()):
            start_idx = i + 1
    lines = lines[start_idx:]

    # 2. Stop immediately at Encoded/Proofread/% metadata/footer notices
    end_idx = len(lines)
    for i, ln in enumerate(lines):
        t = ln.strip()
        if t and STOP_LINE_RE.match(t):
            end_idx = i
            break
    lines = lines[:end_idx]

    # 3. Keep ONLY clean Devanagari lines (preserving inline "var ..." readings)
    cleaned_lines = []
    for ln in lines:
        t = ln.strip()
        if not t:
            cleaned_lines.append("")
            continue
        if t.startswith("$1") or t.startswith("%"):
            continue
        if len(DEVANAGARI_RE.findall(t)) < 2:
            continue
        if devanagari_ratio(t) < 0.70:
            continue
        if HINDI_COMMENTARY_RE.match(t):
            continue
        t = re.sub(r"\t+", " ", t)
        cleaned_lines.append(t)

    blocks = [b.strip() for b in re.split(r"\n\s*\n+", "\n".join(cleaned_lines)) if b.strip()]
    if not blocks:
        return None

    # 4. Separate Devanagari title from verses cleanly
    first_lines = blocks[0].splitlines()
    if len(first_lines) == 1 and len(first_lines[0]) <= 120:
        title = first_lines[0].strip(" ॥।")
        verses = blocks[1:]
    elif not re.search(r"॥\s*[०-९\d]+\s*॥", first_lines[0]) and len(first_lines[0]) <= 120:
        title = first_lines[0].strip(" ॥।")
        rem = "\n".join(first_lines[1:]).strip()
        verses = ([rem] if rem else []) + blocks[1:]
    else:
        title = first_lines[0].strip(" ॥।")[:90]
        verses = blocks

    while verses and verses[0].strip(" ॥।") == title:
        verses = verses[1:]

    if not title or not verses:
        return None

    full_text = "\n\n".join(verses)
    if len(DEVANAGARI_RE.findall(full_text)) < 30:
        return None

    fp = make_fingerprint(full_text)
    uid = "srk_" + hashlib.sha1((title + "|" + fp).encode("utf-8")).hexdigest()[:12]

    return {
        "id": uid,
        "title": title,
        "category": "stotra",
        "source": source,
        "verses": verses,
        "text": full_text,
    }


def fetch_html_with_fallback(session: requests.Session, url: str) -> tuple[str, str]:
    candidates = [url]
    parsed = urlparse(url)
    if "sanskritdocuments.org" in parsed.netloc.lower():
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 1 and parts[0].lower() != "sanskrit":
            candidates.append(f"{parsed.scheme}://{parsed.netloc}/sanskrit/{parts[0]}/")

    last_err = None
    for cand in candidates:
        try:
            resp = session.get(cand, headers=HEADERS, timeout=30, allow_redirects=True)
            print(f"[HTTP]  {resp.status_code} {cand} -> {resp.url} ({len(resp.content)} bytes)")
            if resp.status_code == 404:
                last_err = f"404 Not Found: {cand}"
                continue
            resp.raise_for_status()
            if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "ascii"):
                resp.encoding = resp.apparent_encoding or "utf-8"
            return resp.url, resp.text
        except Exception as exc:
            last_err = str(exc)
            print(f"[WARN]  Fetch failed for {cand}: {exc}")

    raise RuntimeError(last_err or f"Failed to fetch {url}")


def discover_stotra_links(index_url: str, html_text: str) -> list[str]:
    soup = BeautifulSoup(html_text, "lxml")
    base_host = urlparse(index_url).netloc.lower()

    doc_links = []
    fallback_links = []
    seen_doc = set()
    seen_fb = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue

        link_txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if link_txt and SKIP_LINK_TEXT.match(link_txt):
            continue

        full_url = urljoin(index_url, href)
        parsed = urlparse(full_url)
        if parsed.netloc.lower() != base_host:
            continue
        if parsed.query and not re.search(r"lang=(sa|dev|dv)\b", parsed.query, re.I):
            continue

        clean_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if clean_url.rstrip("/") == index_url.rstrip("/"):
            continue

        path_lower = parsed.path.lower()
        if SKIP_URL_PATTERNS.search(path_lower):
            continue

        is_html_like = (
            path_lower.endswith(".html")
            or path_lower.endswith(".htm")
            or ("/doc_" in path_lower and not re.search(r"\.[a-z0-9]{2,5}$", path_lower))
        )
        if not is_html_like:
            continue

        if "/doc_" in path_lower or "/all_sa/" in path_lower:
            if clean_url not in seen_doc:
                seen_doc.add(clean_url)
                doc_links.append(clean_url)
        else:
            if clean_url not in seen_fb:
                seen_fb.add(clean_url)
                fallback_links.append(clean_url)

    return doc_links if doc_links else fallback_links


def is_category_index_url(url: str, discovered_links: list[str]) -> bool:
    path = urlparse(url).path.lower()
    if "/doc_" in path or "/all_sa/" in path:
        return False
    return len(discovered_links) >= 2


def main():
    seen_fp = set()
    stotras = []

    def add_item(item: dict | None, label: str):
        if not item:
            print(f"[SKIP] No clean Devanagari stotra: {label}")
            return
        fp = make_fingerprint(item["text"])
        if fp and fp in seen_fp:
            print(f"[DUP]  Skipped duplicate: {item['title']}")
            return
        seen_fp.add(fp)
        stotras.append(item)
        print(f"[OK]   {item['title']} ({len(item['verses'])} stanzas)")

    # 1. Parse locally saved files in raw_stotras/ (supports multiple stotras in one .txt separated by ===)
    if RAW_DIR.exists():
        local_files = sorted(
            p for p in RAW_DIR.rglob("*")
            if p.is_file() and p.suffix.lower() in (".txt", ".html", ".htm")
        )
        for p in local_files:
            raw = p.read_text(encoding="utf-8", errors="ignore")
            if p.suffix.lower() in (".html", ".htm"):
                add_item(parse_clean_stotra_text(html_to_structured_text(raw), source=str(p)), str(p))
            else:
                chunks = [c.strip() for c in re.split(r"(?m)^\s*===\s*$", raw) if c.strip()]
                for idx, chunk in enumerate(chunks, 1):
                    lbl = f"{p}#{idx}" if len(chunks) > 1 else str(p)
                    add_item(parse_clean_stotra_text(chunk, source=lbl), lbl)

    # 2. Fetch direct stotra URLs (or index pages) listed in sources.txt
    if SOURCES_FILE.exists():
        seed_urls = [
            ln.strip()
            for ln in SOURCES_FILE.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        session = requests.Session()
        target_urls = []
        seen_urls = set()

        for seed in seed_urls:
            try:
                final_url, html_text = fetch_html_with_fallback(session, seed)
                discovered = discover_stotra_links(final_url, html_text)
                if is_category_index_url(final_url, discovered):
                    print(f"[INDEX] {final_url} -> found {len(discovered)} stotra link(s)")
                    for link in discovered:
                        if link not in seen_urls:
                            seen_urls.add(link)
                            target_urls.append(link)
                elif final_url not in seen_urls:
                    seen_urls.add(final_url)
                    add_item(parse_clean_stotra_text(html_to_structured_text(html_text), source=final_url), final_url)
            except Exception as exc:
                print(f"[ERR]   Seed fetch failed: {seed} -> {exc}")

        for i, url in enumerate(target_urls, 1):
            try:
                final_url, html_text = fetch_html_with_fallback(session, url)
                txt = html_to_structured_text(html_text)
                add_item(parse_clean_stotra_text(txt, source=final_url), f"({i}/{len(target_urls)}) {final_url}")
            except Exception as exc:
                print(f"[ERR]  ({i}/{len(target_urls)}) {url} -> {exc}")
            time.sleep(REQUEST_DELAY_SEC)

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0",
        "collection": "Shri Radha Krishna Stotra Sangrah",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(stotras),
        "stotras": stotras,
    }
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nDone! Built {OUT_FILE} with {len(stotras)} unique stotras.")


if __name__ == "__main__":
    main()
