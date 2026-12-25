import argparse
import json
import re
from pathlib import Path

# Non-book folders (scripts, dictionary/kosha, housekeeping)
SKIP_DIRS = {
    "code",
    "kosha",
    "scripts",
    "script",
    "tools",
    "docs",
    "doc",
    "assets",
    "images",
    "meta",
    "metadata",
    "config",
    "configs",
    "dict",
    "dictionary",
    "dictionaries",
    "tests",
    "test",
    "schema",
    "schemas",
}

# Non-book or sidecar filename markers
SKIP_FILE_RE = re.compile(
    r"(?:^|[_-])("
    r"meta|metadata|config|manifest|package|tsconfig|schema|"
    r"index|catalog|catalogue|list|readme|summary|notes|"
    r"glossary|dict|dictionary|kosha|ap90|anvaya|"
    r"translation|translations|commentary|padachheda|aug|ai"
    r")(?:$|[_-])",
    re.IGNORECASE,
)

# Pure content keys only (drops deprecated "i" and augmentation/site fields)
PURE_ENTRY_KEYS = ("c", "n", "sp", "v", "t", "og")

ALLOWED_LABEL_KEYS = {
    "c", "n", "id", "k", "num", "number", "chapter", "book",
    "title", "name", "label", "sa", "t",
}


def natural_key(path_obj):
    parts = re.split(r"(\d+)", path_obj.stem.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def clean_scalar(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        s = value.strip()
        return s if s else None
    if isinstance(value, (int, float)):
        return str(value)
    return None


def clean_label_structure(obj):
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            k_str = str(k)
            if k_str.lower() in {
                "ai", "aigenerated", "showinline", "anv", "es", "hs",
                "url", "source", "summary", "meta", "metadata", "credits", "license",
            }:
                continue
            if isinstance(v, (dict, list)):
                sub = clean_label_structure(v)
                if sub:
                    cleaned[k_str] = sub
            else:
                scalar = clean_scalar(v)
                if scalar is not None and not re.search(r"https?://", scalar, re.I):
                    cleaned[k_str] = scalar
        return cleaned
    if isinstance(obj, list):
        items = []
        for item in obj:
            if isinstance(item, dict):
                sub_item = {}
                for k, v in item.items():
                    if str(k).lower() in ALLOWED_LABEL_KEYS:
                        scalar = clean_scalar(v)
                        if scalar is not None and not re.search(r"https?://", scalar, re.I):
                            sub_item[str(k)] = scalar
                if sub_item:
                    items.append(sub_item)
            else:
                scalar = clean_scalar(item)
                if scalar is not None and not re.search(r"https?://", scalar, re.I):
                    items.append(scalar)
        return items
    return None


def is_book_payload(raw):
    if not isinstance(raw, dict):
        return False
    data = raw.get("data")
    if not isinstance(data, list) or not data:
        return False
    return any(
        isinstance(entry, dict)
        and any(isinstance(entry.get(k), str) and entry.get(k).strip() for k in ("v", "t", "og"))
        for entry in data[:25]
    )


def clean_entries(raw_entries):
    cleaned = []
    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        out_entry = {}
        for key in PURE_ENTRY_KEYS:
            val = clean_scalar(entry.get(key))
            if val is not None:
                out_entry[key] = val
        if any(k in out_entry for k in ("v", "t", "og")):
            cleaned.append(out_entry)
    return cleaned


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
        for x in incoming:
            sig = json.dumps(x, ensure_ascii=False, sort_keys=True)
            if sig not in seen:
                merged.append(x)
                seen.add(sig)
        return merged
    return existing


def dump_json_bytes(doc, compact=False):
    if compact:
        return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")


def split_by_byte_budget(entries, base_bytes, max_bytes, compact=False):
    seps = (",", ":") if compact else (", ", ": ")
    budget = max(1024 * 1024, max_bytes - base_bytes - 4096)
    chunks, current, used = [], [], 0
    for entry in entries:
        entry_bytes = len(json.dumps(entry, ensure_ascii=False, separators=seps).encode("utf-8"))
        overhead = 2 if compact else 80
        if current and used + entry_bytes + overhead > budget:
            chunks.append(current)
            current, used = [], 0
        current.append(entry)
        used += entry_bytes + overhead
    if current:
        chunks.append(current)
    return chunks


def write_doc_safely(out_path, doc, max_bytes, compact=False):
    payload = dump_json_bytes(doc, compact=compact)
    if len(payload) <= max_bytes:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(payload)
        return 1

    # Auto-split if a single file would approach GitHub's file size limits
    base_doc = {k: v for k, v in doc.items() if k != "data"}
    base_bytes = len(dump_json_bytes(dict(base_doc, data=[]), compact=compact))
    chunks = split_by_byte_budget(doc["data"], base_bytes, max_bytes, compact=compact)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for idx, chunk in enumerate(chunks, 1):
        part_doc = dict(base_doc, data=chunk)
        part_path = out_path.with_name(f"{out_path.stem}_part{idx}.json")
        part_path.write_bytes(dump_json_bytes(part_doc, compact=compact))
    return len(chunks)


def find_book_files(folder):
    return sorted(
        (p for p in folder.glob("*.json") if p.is_file() and not SKIP_FILE_RE.search(p.stem)),
        key=natural_key,
    )


def main():
    parser = argparse.ArgumentParser(description="Extract pure book JSON files only.")
    parser.add_argument("--repo", required=True, help="Path to cloned upstream data repo.")
    parser.add_argument("--out", required=True, help="Output folder for pure book JSONs.")
    parser.add_argument("--keep-shards", action="store_true", help="Keep original shard files.")
    parser.add_argument("--compact", action="store_true", help="Minify JSON to save repo space.")
    parser.add_argument("--no-labels", action="store_true", help="Keep only title and data.")
    parser.add_argument("--max-mb", type=int, default=45, help="Auto-split threshold in MB.")
    args = parser.parse_args()

    repo_dir = Path(args.repo).resolve()
    out_dir = Path(args.out).resolve()
    max_bytes = max(5, args.max_mb) * 1024 * 1024
    out_dir.mkdir(parents=True, exist_ok=True)

    total_books = 0
    total_files = 0
    total_entries = 0
    skipped_folders = []

    for folder in sorted(repo_dir.iterdir(), key=lambda p: p.name.lower()):
        if not folder.is_dir():
            continue
        if folder.name.startswith((".", "_")) or folder.name.lower() in SKIP_DIRS:
            skipped_folders.append(folder.name)
            continue

        valid_parts = []
        for jf in find_book_files(folder):
            try:
                raw = json.loads(jf.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                print(f"[WARN] Skipping {jf.relative_to(repo_dir)}: {exc}")
                continue
            if not is_book_payload(raw):
                continue
            entries = clean_entries(raw["data"])
            if entries:
                valid_parts.append((jf, raw, entries))

        if not valid_parts:
            skipped_folders.append(folder.name)
            continue

        total_books += 1

        def build_doc(title, books_lbl, chapters_lbl, entries):
            d = {"title": title or folder.name}
            if not args.no_labels:
                if books_lbl:
                    d["books"] = books_lbl
                if chapters_lbl:
                    d["chapters"] = chapters_lbl
            d["data"] = entries
            return d

        use_shards = args.keep_shards and len(valid_parts) > 1
        if not use_shards:
            merged_title, merged_books, merged_chapters, merged_data = None, None, None, []
            for _, raw, entries in valid_parts:
                if not merged_title:
                    merged_title = clean_scalar(raw.get("title"))
                if not args.no_labels:
                    merged_books = merge_label_field(merged_books, clean_label_structure(raw.get("books")))
                    merged_chapters = merge_label_field(merged_chapters, clean_label_structure(raw.get("chapters")))
                merged_data.extend(entries)

            merged_doc = build_doc(merged_title, merged_books, merged_chapters, merged_data)
            if len(valid_parts) > 1 and len(dump_json_bytes(merged_doc, compact=args.compact)) > max_bytes:
                use_shards = True
            else:
                written = write_doc_safely(out_dir / f"{folder.name}.json", merged_doc, max_bytes, args.compact)
                total_files += written
                total_entries += len(merged_data)
                note = f", split into {written} parts" if written > 1 else ""
                print(f"[OK] {folder.name}.json ({len(merged_data)} entries{note})")

        if use_shards:
            book_entries = 0
            for jf, raw, entries in valid_parts:
                shard_doc = build_doc(
                    clean_scalar(raw.get("title")),
                    None if args.no_labels else clean_label_structure(raw.get("books")),
                    None if args.no_labels else clean_label_structure(raw.get("chapters")),
                    entries,
                )
                written = write_doc_safely(out_dir / folder.name / jf.name, shard_doc, max_bytes, args.compact)
                total_files += written
                book_entries += len(entries)
            total_entries += book_entries
            print(f"[OK] {folder.name}/ ({len(valid_parts)} shards, {book_entries} entries)")

    print("\n--- Summary ---")
    print(f"Pure books extracted : {total_books}")
    print(f"JSON files written   : {total_files}")
    print(f"Total entries        : {total_entries}")
    print(f"Skipped non-books    : {', '.join(skipped_folders) if skipped_folders else 'none'}")


if __name__ == "__main__":
    main()
