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
OUT_FILE = Path("dist/shri_radha_krishna_stotra_sangrah.json")

REQUEST_DELAY_SEC = 0.20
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
HINDI_COMMENTARY_RE = re.compile(r"^(अर्थ|भावार्थ|अनुवाद|व्याख्या|टिप्पणी|नोट)\s*[—:-]")
GENERIC_INVOCATION_RE = re.compile(
    r"^(?:ॐ\s*)?(?:श्रीगणेशाय|श्रीपरमात्मने|श्रीहरये|श्रीकृष्णाय|श्रीराधिकायै|श्रीराधाकृष्णाय|श्रीगुरुभ्यो)\s+नमः$|^श्रीहरिः$|^अथ$"
)
UI_NAV_DEV_RE = re.compile(
    r"^(?:मुख्यपृष्ठम्?|अन्वेषणम्?|देवनागरी|संस्कृतम्|सूची|अग्रिमम्|पूर्वम्|वर्ग|लेखक|देव|देवी|अवतार)$"
)


def devanagari_ratio(text: str) -> float:
    letters = re.findall(r"[A-Za-z\u0900-\u097F]", text)
    if not letters:
        return 0.0
    return len(DEVANAGARI_RE.findall(text)) / len(letters)


def clean_line(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip()


def make_fingerprint(text: str) -> str:
    dev_only = re.sub(r"[^\u0905-\u0939\u093E-\u094C]", "", text)
    return dev_only[:48]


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
            print(f"[HTTP]  {resp.status_code} {cand} (final: {resp.url}, {len(resp.content)} bytes)")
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
    sample_hrefs = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if len(sample_hrefs) < 12:
            sample_hrefs.append(href)
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue

        link_txt = clean_line(a.get_text(" ", strip=True))
        if link_txt and SKIP_LINK_TEXT.match(link_txt):
            continue

        full_url = urljoin(index_url, href)
        parsed = urlparse(full_url)
        if parsed.netloc.lower() != base_host:
            continue

        # Ignore alternate-script query links (?lang=ia, ?lang=ta, etc.), keep default or ?lang=sa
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

    chosen = doc_links if doc_links else fallback_links
    if not chosen:
        title_txt = clean_line(soup.title.get_text()) if soup.title else "(no title)"
        print(f"[DEBUG] 0 links discovered on {index_url} | title={title_txt!r} | sample_hrefs={sample_hrefs}")
    return chosen


def is_category_index_url(url: str, discovered_links: list[str]) -> bool:
    path = urlparse(url).path.lower()
    if "/doc_" not in path and "/all_sa/" not in path and len(discovered_links) >= 1:
        return True
    if path.endswith("/") and len(discovered_links) >= 2:
        return True
    return False


def extract_stotra_from_html(url: str, html_text: str) -> dict | None:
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

    title = ""
    for htag in container.find_all(["h1", "h2", "h3"]):
        t = clean_line(htag.get_text(" ", strip=True))
        t = re.split(r"\s*[\|\-–—]\s*", t)[0].strip(" ॥।")
        if (
            len(DEVANAGARI_RE.findall(t)) >= 3
            and devanagari_ratio(t) >= 0.70
            and not GENERIC_INVOCATION_RE.match(t)
            and not UI_NAV_DEV_RE.match(t)
        ):
            title = t
            break

    for br in container.find_all("br"):
        br.replace_with("\n")
    for blk_tag in container.find_all(
        ["p", "div", "pre", "blockquote", "h1", "h2", "h3", "h4", "li"]
    ):
        blk_tag.insert_before("\n\n")
        blk_tag.insert_after("\n\n")

    raw_blocks = re.split(r"\n\s*\n+", container.get_text())

    stanzas = []
    for blk in raw_blocks:
        kept = []
        for raw_ln in blk.splitlines():
            ln = clean_line(raw_ln)
            if not ln:
                continue
            if len(DEVANAGARI_RE.findall(ln)) < 2:
                continue
            if devanagari_ratio(ln) < 0.72:
                continue
            if HINDI_COMMENTARY_RE.match(ln) or UI_NAV_DEV_RE.match(ln):
                continue
            kept.append(ln)
        if kept:
            stanza = "\n".join(kept)
            if not stanzas or stanzas[-1] != stanza:
                stanzas.append(stanza)

    if not title and stanzas:
        for st in stanzas[:3]:
            for ln in st.splitlines()[:2]:
                cand = ln.strip(" ॥।")
                if (
                    4 <= len(cand) <= 120
                    and devanagari_ratio(cand) >= 0.75
                    and not GENERIC_INVOCATION_RE.match(cand)
                ):
                    title = cand
                    break
            if title:
                break

    if stanzas and title and stanzas[0].strip(" ॥।") == title.strip(" ॥।"):
        stanzas = stanzas[1:]

    if not title or not stanzas:
        return None

    full_text = "\n\n".join(stanzas)
    if len(DEVANAGARI_RE.findall(full_text)) < 35:
        return None

    fp = make_fingerprint(full_text)
    uid = "srk_" + hashlib.sha1((title + "|" + fp).encode("utf-8")).hexdigest()[:12]

    return {
        "id": uid,
        "title": title,
        "category": "stotra",
        "source": url,
        "verses": stanzas,
        "text": full_text,
    }


def main():
    if not SOURCES_FILE.exists():
        raise FileNotFoundError("sources.txt not found")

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
            else:
                if final_url not in seen_urls:
                    seen_urls.add(final_url)
                    target_urls.append(final_url)
        except Exception as exc:
            print(f"[ERR]   Seed fetch failed: {seed} -> {exc}")

    print(f"\nTotal stotra URLs queued: {len(target_urls)}\n")

    seen_fp = set()
    stotras = []

    for i, url in enumerate(target_urls, 1):
        try:
            final_url, html_text = fetch_html_with_fallback(session, url)
            item = extract_stotra_from_html(final_url, html_text)
            if not item:
                print(f"[SKIP] ({i}/{len(target_urls)}) No clean Devanagari stotra: {final_url}")
            else:
                fp = make_fingerprint(item["text"])
                if fp and fp in seen_fp:
                    print(f"[DUP]  ({i}/{len(target_urls)}) Skipped duplicate: {item['title']}")
                else:
                    seen_fp.add(fp)
                    stotras.append(item)
                    print(f"[OK]   ({i}/{len(target_urls)}) {item['title']} ({len(item['verses'])} stanzas)")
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
