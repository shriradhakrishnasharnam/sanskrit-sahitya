import json
import os
import re
import hashlib
from datetime import datetime, timezone
from pathlib import Path
import requests
from bs4 import BeautifulSoup

SOURCES_FILE = Path("sources.txt")
OUT_FILE = Path("dist/shri_radha_krishna_stotra_sangrah.json")

# Remove boilerplate containers before reading text
NOISE_TAGS = ["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "iframe", "button"]
NOISE_CLASS_RE = re.compile(
    r"(nav|menu|sidebar|footer|header|breadcrumb|share|social|comment|related|advert|ad-|cookie|popup|toc|pagination)",
    re.I,
)

# Common Hindi translation markers to exclude (keeps pure original Devanagari stotra text)
HINDI_PROSE_RE = re.compile(
    r"(^|\s)(है|हैं|था|थी|थे|नहीं|करता|करते|करती|चाहिये|चाहिए|होता|होती|होते|गये|गयी|गया|अर्थात्|क्योंकि|किन्तु|परन्तु|इसके|उनके|उनकी|उनका|अपनी|अपने|द्वारा|लिये)(\s|[।॥,!?\-—]|$)"
)

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
LATIN_RE = re.compile(r"[A-Za-z]")


def devanagari_ratio(text: str) -> float:
    letters = re.findall(r"[A-Za-z\u0900-\u097F]", text)
    if not letters:
        return 0.0
    dev = len(DEVANAGARI_RE.findall(text))
    return dev / len(letters)


def clean_line(line: str) -> str:
    line = re.sub(r"\s+", " ", line).strip()
    return line


def is_clean_verse_line(line: str) -> bool:
    if len(line) < 6:
        return False
    # Must be overwhelmingly Devanagari (rejects English nav/translations)
    if devanagari_ratio(line) < 0.85:
        return False
    # Reject explicit translation prefixes & Hindi commentary sentences
    if re.match(r"^(अर्थ|भावार्थ|अनुवाद|व्याख्या|टिप्पणी|नोट)\s*[—:-]", line):
        return False
    if HINDI_PROSE_RE.search(line):
        return False
    return True


def make_fingerprint(text: str) -> str:
    dev_only = re.sub(r"[^\u0905-\u0939\u093E-\u094C]", "", text)
    return dev_only[:48]


def extract_stotra(url: str) -> dict | None:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PersonalStotraArchiver/1.0)"}
    resp = requests.get(url, headers=headers, timeout=25)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"

    soup = BeautifulSoup(resp.text, "lxml")

    # Strip navigation, headers, footers, scripts, and noisy blocks
    for tag in soup(NOISE_TAGS):
        tag.decompose()
    for el in list(soup.find_all(True)):
        cls_id = " ".join(el.get("class", [])) + " " + str(el.get("id", ""))
        if cls_id.strip() and NOISE_CLASS_RE.search(cls_id):
            el.decompose()

    # Extract clean Devanagari title (prefer <h1>, fallback to <title>)
    title = ""
    for cand in [soup.find("h1"), soup.find("h2"), soup.find("title")]:
        if cand:
            t = clean_line(cand.get_text(" ", strip=True))
            # Strip site-name suffixes separated by | or -
            t = re.split(r"\s*[\|\-–—]\s*", t)[0].strip()
            if devanagari_ratio(t) >= 0.70 and len(t) >= 4:
                title = t
                break

    # Focus on main/article container if present
    container = soup.find("article") or soup.find("main") or soup.body
    if not container:
        return None

    # Collect clean Devanagari stanzas from block elements
    stanzas = []
    for blk in container.find_all(["p", "div", "pre", "blockquote"]):
        # Skip outer wrapper divs that contain child blocks
        if blk.name == "div" and blk.find(["p", "div", "pre"]):
            continue
        raw_lines = [clean_line(x) for x in blk.get_text("\n").splitlines()]
        kept = [ln for ln in raw_lines if is_clean_verse_line(ln)]
        if kept:
            stanza = "\n".join(kept)
            if not stanzas or stanzas[-1] != stanza:
                stanzas.append(stanza)

    if not title and stanzas:
        first_line = stanzas[0].splitlines()[0]
        title = first_line.strip("॥। ")

    if not title or not stanzas:
        return None

    full_text = "\n\n".join(stanzas)
    if len(DEVANAGARI_RE.findall(full_text)) < 40:
        return None

    uid = "srk_" + hashlib.sha1((title + "|" + make_fingerprint(full_text)).encode("utf-8")).hexdigest()[:12]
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

    urls = [
        ln.strip()
        for ln in SOURCES_FILE.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]

    seen_fp = set()
    stotras = []

    for url in urls:
        try:
            item = extract_stotra(url)
            if not item:
                print(f"[SKIP] No clean Devanagari stotra found: {url}")
                continue
            fp = make_fingerprint(item["text"])
            if fp and fp in seen_fp:
                print(f"[DUP]  Skipped duplicate: {item['title']}")
                continue
            seen_fp.add(fp)
            stotras.append(item)
            print(f"[OK]   {item['title']} ({len(item['verses'])} stanzas)")
        except Exception as exc:
            print(f"[ERR]  {url} -> {exc}")

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0",
        "collection": "Shri Radha Krishna Stotra Sangrah",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(stotras),
        "stotras": stotras,
    }
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nBuilt {OUT_FILE} with {len(stotras)} unique stotras.")


if __name__ == "__main__":
    main()
