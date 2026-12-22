import json, re, sys, time, unicodedata
from pathlib import Path
from urllib.parse import urlparse
import requests
from bs4 import BeautifulSoup

DEVA = re.compile(r"[\u0904-\u0939\u0950\u0958-\u0961]")
LATIN = re.compile(r"[A-Za-z]")
NUMBER = re.compile(r"॥\s*([०-९0-9]+)\s*॥\s*$")

def page_lines(html):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script","style","noscript","select","nav","header","footer","form","button"]):
        t.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for t in soup.find_all(["p","div","pre","li","tr","h1","h2","h3","h4","h5","h6"]):
        t.insert_before("\n")
        t.append("\n")
    out = []
    for raw in soup.get_text().splitlines():
        s = unicodedata.normalize("NFC", raw).replace("$1", "").replace("\xa0", " ")
        s = re.sub(r"\([^()]*[A-Za-z][^()]*\)", "", s)
        s = re.sub(r"[ \t]+", " ", s).strip()
        if s:
            out.append(s)
    return out

def is_text(s):
    return not s.startswith("%") and not LATIN.search(s) and bool(DEVA.search(s) or "॥" in s)

def extract(html):
    lines = page_lines(html)
    danda = [i for i, s in enumerate(lines) if is_text(s) and ("।" in s or "॥" in s)]
    if not danda:
        raise ValueError("no Devanagari verses found")
    start = danda[0]
    if not (lines[start].startswith("॥") and not NUMBER.search(lines[start])):
        if start > 0 and is_text(lines[start-1]):
            start -= 1
    body = []
    for s in lines[start:]:
        if s.startswith("%"):
            continue
        if LATIN.search(s):
            if body and "॥" in body[-1] and "इति" in " ".join(body[-4:]):
                break
            continue
        if is_text(s):
            body.append(s)
    title = body.pop(0)
    colophon = []
    for i in range(len(body)-1, -1, -1):
        if re.match(r"^[॥\s]*(ॐ\s*)?इति", body[i]):
            end = i
            while end < len(body)-1 and "॥" not in body[end]:
                end += 1
            while end+1 < len(body) and body[end+1].startswith("॥"):
                end += 1
            colophon, body = body[i:end+1], body[:i]
            break
    verses, buf = [], []
    for s in body:
        buf.append(s)
        if "॥" in s:
            m = NUMBER.search(s)
            verses.append({"number": int(m.group(1)) if m else None, "lines": buf})
            buf = []
    if buf:
        verses.append({"number": None, "lines": buf})
    return {"title": title, "verses": verses, "colophon": colophon}

def main():
    Path("json").mkdir(exist_ok=True)
    failed = 0
    for url in Path("urls.txt").read_text(encoding="utf-8").split():
        try:
            r = requests.get(url, timeout=30, headers={"User-Agent": "personal-study-fetcher/1.0"})
            r.raise_for_status()
            r.encoding = "utf-8"
            data = extract(r.text)
            name = Path(urlparse(url).path.rstrip("/")).stem or "index"
            Path(f"json/{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"OK {url}: {len(data['verses'])} verses, colophon {'yes' if data['colophon'] else 'NOT FOUND'}")
        except Exception as e:
            failed += 1
            print(f"FAIL {url}: {e}")
        time.sleep(2)
    sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()
