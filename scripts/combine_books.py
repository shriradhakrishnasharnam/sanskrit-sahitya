import argparse
import gzip
import json
import re
from pathlib import Path

# Starter section mapping (edit freely to match your website's exact section IDs).
# Any book not listed here is safely placed in "general" so nothing is dropped.
SECTION_MAP = {
    "mahabharatam": "epics",
    "ramayanam": "epics",
    "champuramayanam": "epics",
    "vishnupuranam": "puranas",
    "yogavasishtham": "philosophy",
    "shankaradigvijayam": "philosophy",
    "shakuntalam": "drama",
    "uttararamacaritam": "drama",
    "mrcchakatikam": "drama",
    "mudrarakshasam": "drama",
    "swapnavasavadattam": "drama",
    "vikramorvasiyam": "drama",
    "natyashastram": "poetics_shastra",
    "kavyaprakasha": "poetics_shastra",
    "kavyadarsha": "poetics_shastra",
    "dhvanyaloka": "poetics_shastra",
    "rasagangadhara": "poetics_shastra",
    "kathasaritsagara": "stories",
    "krishnakarnamrtam": "kavya_devotional",
    "rtusamharam": "kavya_devotional",
}

PART_RE = re.compile(r"^(.+)_part(\d+)$", re.IGNORECASE)


def natural_key(text):
    parts = re.split(r"(\d+)", text.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def detect_section(book_id, title=""):
    key = book_id.lower()
    if key in SECTION_MAP:
        return SECTION_MAP[key]

    # Simple name-based grouping fallback for remaining books
    combined = f"{key} {title.lower()}"
    if any(w in combined for w in ("purana", "puranam", "पुराण")):
        return "puranas"
    if any(w in combined for w in ("upanishad", "gita", "sutra", "darshana", "vedanta", "nyaya", "mimamsa", "yoga")):
        return "philosophy"
    if any(w in combined for w in ("nataka", "natakam", "charita", "caritam", "shakuntala")):
        return "drama"
    if any(w in combined for w in ("shastra", "vyakarana", "kosha", "alankara", "kavya")):
        return "poetics_shastra"
    if any(w in combined for w in ("katha", "panchatantra", "hitopadesha", "vetala")):
        return "stories"
    if any(w in combined for w in ("stotra", "stotram", "shataka", "ashtaka", "kavacha", "amrtam", "gita")):
        return "kavya_devotional"
    return "general"


def merge_label_field(existing, incoming):
    if not incoming:
        return existing
    if not existing:
        return incoming
    if isinstance(existing, dict) and isinstance(incoming, dict):
        merged = dict(existing)
        for k, v in incoming.items():
            if k not in merged:
                merged[k] = v
        return merged
    if isinstance(existing, list) and isinstance(incoming, list):
        seen = {json.dumps(x, ensure_ascii=False, sort_keys=True) for x in existing}
        merged = list(existing)
        for item in incoming:
            sig = json.dumps(item, ensure_ascii=False, sort_keys=True)
            if sig not in seen:
                merged.append(item)
                seen.add(sig)
        return merged
    return existing


def dump_json_bytes(obj, compact=True):
    if compact:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


def collect_book_groups(books_dir):
    """Group single files, _partN splits, and sharded subfolders under one book_id."""
    groups = {}

    for item in sorted(books_dir.iterdir(), key=lambda p: natural_key(p.name)):
        if item.name.startswith("."):
            continue

        if item.is_file() and item.suffix.lower() == ".json":
            m = PART_RE.match(item.stem)
            book_id = m.group(1) if m else item.stem
            sort_hint = int(m.group(2)) if m else 0
            groups.setdefault(book_id, []).append((sort_hint, item.name.lower(), item))

        elif item.is_dir():
            book_id = item.name
            for sub in sorted(item.glob("*.json"), key=lambda p: natural_key(p.name)):
                groups.setdefault(book_id, []).append((1, sub.name.lower(), sub))

    for book_id in groups:
        groups[book_id].sort(key=lambda t: (t[0], natural_key(t[1])))
    return groups


def main():
    parser = argparse.ArgumentParser(description="Combine extracted book JSONs into a section-routed bundle.")
    parser.add_argument("--books-dir", default="books", help="Directory containing extracted book JSON files.")
    parser.add_argument("--out-dir", default="combined", help="Output directory for combined JSON files.")
    parser.add_argument("--layout", choices=("flat", "nested"), default="flat", help="Bundle layout: flat or nested under sections.")
    parser.add_argument("--compact", action="store_true", help="Minify output JSON to reduce file size.")
    parser.add_argument("--by-section", action="store_true", help="Also emit one JSON file per section.")
    parser.add_argument("--gzip", action="store_true", help="Also write all_books_bundle.json.gz.")
    args = parser.parse_args()

    books_dir = Path(args.books_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    if not books_dir.exists():
        raise SystemExit(f"Books folder not found: {books_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    groups = collect_book_groups(books_dir)
    if not groups:
        raise SystemExit(f"No JSON files found in: {books_dir}")

    all_books = {}
    sections_index = {}
    catalog = []
    skipped = []
    total_files_read = 0
    total_entries = 0

    for book_id, file_tuples in sorted(groups.items(), key=lambda kv: natural_key(kv[0])):
        merged_title = None
        merged_books_lbl = None
        merged_chapters_lbl = None
        merged_data = []
        source_files = []

        for _, _, path in file_tuples:
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                skipped.append(f"{path.name} ({exc})")
                continue

            if not isinstance(raw, dict) or not isinstance(raw.get("data"), list):
                skipped.append(f"{path.name} (missing data list)")
                continue

            total_files_read += 1
            source_files.append(str(path.relative_to(books_dir)))
            if not merged_title and isinstance(raw.get("title"), str) and raw["title"].strip():
                merged_title = raw["title"].strip()
            merged_books_lbl = merge_label_field(merged_books_lbl, raw.get("books"))
            merged_chapters_lbl = merge_label_field(merged_chapters_lbl, raw.get("chapters"))
            merged_data.extend(raw["data"])

        if not merged_data:
            continue

        title = merged_title or book_id
        section = detect_section(book_id, title)

        book_obj = {
            "id": book_id,
            "section": section,
            "title": title,
        }
        if merged_books_lbl:
            book_obj["books"] = merged_books_lbl
        if merged_chapters_lbl:
            book_obj["chapters"] = merged_chapters_lbl
        book_obj["data"] = merged_data

        all_books[book_id] = book_obj
        sections_index.setdefault(section, []).append(book_id)
        total_entries += len(merged_data)

        catalog.append(
            {
                "id": book_id,
                "title": title,
                "section": section,
                "entry_count": len(merged_data),
                "source_files": source_files,
            }
        )

    if args.layout == "nested":
        nested_sections = {}
        for sec, ids in sorted(sections_index.items()):
            nested_sections[sec] = {bid: all_books[bid] for bid in ids}
        bundle = {
            "schema_version": 1,
            "total_books": len(all_books),
            "total_entries": total_entries,
            "sections": nested_sections,
        }
    else:
        bundle = {
            "schema_version": 1,
            "total_books": len(all_books),
            "total_entries": total_entries,
            "sections": {sec: ids for sec, ids in sorted(sections_index.items())},
            "books": all_books,
        }

    bundle_bytes = dump_json_bytes(bundle, compact=args.compact)
    bundle_path = out_dir / "all_books_bundle.json"
    bundle_path.write_bytes(bundle_bytes)
    bundle_mb = len(bundle_bytes) / (1024 * 1024)

    if args.gzip:
        gz_path = out_dir / "all_books_bundle.json.gz"
        with gzip.open(gz_path, "wb", compresslevel=6) as gz:
            gz.write(bundle_bytes)
        gz_mb = gz_path.stat().st_size / (1024 * 1024)
        print(f"Wrote {gz_path.name} ({gz_mb:.2f} MB)")

    catalog_doc = {
        "schema_version": 1,
        "total_source_files_read": total_files_read,
        "total_books": len(all_books),
        "total_entries": total_entries,
        "sections": {sec: len(ids) for sec, ids in sorted(sections_index.items())},
        "books": catalog,
    }
    catalog_path = out_dir / "catalog_index.json"
    catalog_path.write_bytes(dump_json_bytes(catalog_doc, compact=False))

    if args.by_section:
        sec_dir = out_dir / "by_section"
        sec_dir.mkdir(parents=True, exist_ok=True)
        for sec, ids in sorted(sections_index.items()):
            sec_payload = {
                "schema_version": 1,
                "section": sec,
                "total_books": len(ids),
                "books": {bid: all_books[bid] for bid in ids},
            }
            sec_path = sec_dir / f"{sec}.json"
            sec_bytes = dump_json_bytes(sec_payload, compact=args.compact)
            sec_path.write_bytes(sec_bytes)
            print(f"  section/{sec}.json -> {len(ids)} books ({len(sec_bytes) / (1024 * 1024):.2f} MB)")

    print("\n--- Combine Summary ---")
    print(f"Source JSON files read : {total_files_read}")
    print(f"Combined books         : {len(all_books)}")
    print(f"Total entries          : {total_entries}")
    print(f"all_books_bundle.json  : {bundle_mb:.2f} MB")
    print(f"Sections               : {', '.join(f'{k} ({len(v)})' for k, v in sorted(sections_index.items()))}")
    if skipped:
        print(f"Skipped files          : {len(skipped)} -> {', '.join(skipped[:10])}")


if __name__ == "__main__":
    main()
