import argparse
import json
import re
from pathlib import Path

# Non-book folders skipped from literary books/ (reference items handled separately when --ref-out is set)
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

# Non-book or sidecar filename markers for literary books/
SKIP_FILE_RE = re.compile(
    r"(?:^|[_-])("
    r"meta|metadata|config|manifest|package|tsconfig|schema|"
    r"index|catalog|catalogue|list|readme|summary|notes|"
    r"glossary|dict|dictionary|kosha|ap90|anvaya|"
    r"translation|translations|commentary|padachheda|aug|ai"
    r")(?:$|[_-])",
    re.IGNORECASE,
)

# Narrower skip regex for kosha/ and reference folders so ap90/kosha files are NOT filtered out
REF_SKIP_FILE_RE = re.compile(
    r"(?:^|[_-])(package|tsconfig|config|manifest|schema|readme)(?:$|[_-])",
    re.IGNORECASE,
)

# Pure literary content keys only (drops deprecated "i" and augmentation/site fields)
PURE_ENTRY_KEYS = ("c", "n", "sp", "v", "t", "og")

ALLOWED_LABEL_KEYS = {
    "c", "n", "id", "k", "num", "number", "chapter", "book",
    "title", "name", "label", "sa", "t",
}

BLOCK_META_KEYS = {
    "ai", "aigenerated", "showinline", "anv", "es", "hs",
    "url", "source", "summary", "meta", "metadata", "credits", "license",
}

BLOCK_REF_KEYS = BLOCK_META_KEYS | {"i", "audio", "audios"}


def natural_key(value):
    text = value.stem.lower() if isinstance(value, Path) else str(value).lower()
    parts = re.split(r"(\d+)", text)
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
            if k_str.lower() in BLOCK_META_KEYS:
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


def clean_reference_obj(obj):
    """Recursively keep real reference/dictionary values while dropping site/UI/augmentation keys."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            k_str = str(k)
            if k_str.lower() in BLOCK_REF_KEYS:
                continue
            val = clean_reference_obj(v)
            if val is not None and val != "" and val != {} and val != []:
                out[k_str] = val
        return out
    if isinstance(obj, list):
        out = []
        for item in obj:
            val = clean_reference_obj(item)
            if val is not None and val != "" and val != {} and val != []:
                out.append(val)
        return out
    if isinstance(obj, str):
        s = obj.strip()
        return s if s else None
    return obj


def describe_structure(obj):
    if isinstance(obj, list):
        sample_keys = list(obj[0].keys())[:8] if obj and isinstance(obj[0], dict) else []
        extra = f", first_keys={sample_keys}" if sample_keys else ""
        return f"list(len={len(obj)}{extra})"
    if isinstance(obj, dict):
        keys = list(obj.keys())[:8]
        first_val = next(iter(obj.values()), None)
        return f"dict(len={len(obj)}, keys={keys}, val_type={type(first_val).__name__})"
    return f"{type(obj).__name__}"


def inspect_book_payload(raw):
    if not isinstance(raw, dict):
        return False, f"root_type={type(raw).__name__}"
    data = raw.get("data")
    if not isinstance(data, list) or not data:
        return False, f"missing_or_empty_data (top_keys={list(raw.keys())[:8]})"
    for entry in data:
        if isinstance(entry, dict) and any(
            isinstance(entry.get(k), str) and entry.get(k).strip() for k in ("v", "t", "og")
        ):
            return True, ""
    sample_keys = []
    for entry in data[:5]:
        if isinstance(entry, dict):
            sample_keys = list(entry.keys())[:10]
            break
    return False, f"no_v_t_og_text (entry_keys={sample_keys})"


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

    if isinstance(doc, dict) and isinstance(doc.get("data"), list):
        base_doc = {k: v for k, v in doc.items() if k != "data"}
        base_bytes = len(dump_json_bytes(dict(base_doc, data=[]), compact=compact))
        chunks = split_by_byte_budget(doc["data"], base_bytes, max_bytes, compact=compact)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        for idx, chunk in enumerate(chunks, 1):
            part_doc = dict(base_doc, data=chunk)
            part_path = out_path.with_name(f"{out_path.stem}_part{idx}.json")
            part_path.write_bytes(dump_json_bytes(part_doc, compact=compact))
        return len(chunks)

    print(f"[WARN] {out_path.name} is {len(payload) / (1024 * 1024):.2f} MB (> {max_bytes // (1024 * 1024)} MB) and non-list; writing as-is.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    return 1


def inspect_folder_files(folder):
    all_top_json = sorted((p for p in folder.glob("*.json") if p.is_file()), key=natural_key)
    matched = [p for p in all_top_json if not SKIP_FILE_RE.search(p.stem)]
    filtered = [p for p in all_top_json if SKIP_FILE_RE.search(p.stem)]
    nested = []
    if not matched:
        nested = sorted(
            (p for p in folder.rglob("*.json") if p.is_file() and p.parent != folder),
            key=lambda p: natural_key(str(p.relative_to(folder))),
        )
    return matched, filtered, nested


def extract_reference_datasets(repo_dir, ref_out, max_bytes, compact=False):
    """Extract ashtadhyayi, chhanda.json, dhatu.json, and kosha/ cleanly (skips audio maps and code/)."""
    ref_out.mkdir(parents=True, exist_ok=True)
    print("\n--- Reference Datasets ---")
    ref_files_written = 0

    # 1. Single-file structured reference datasets: ashtadhyayi, chhanda (excluding audio*), dhatu
    for folder_name in ("ashtadhyayi", "chhanda", "dhatu"):
        folder = repo_dir / folder_name
        if not folder.is_dir():
            continue
        for jf in sorted(folder.glob("*.json"), key=natural_key):
            if REF_SKIP_FILE_RE.search(jf.stem):
                continue
            if folder_name == "chhanda" and jf.stem.lower().startswith("audio"):
                print(f"[SKIP] {folder_name}/{jf.name} (audio map, not book text)")
                continue

            try:
                raw = json.loads(jf.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                print(f"[WARN] Skipping reference {folder_name}/{jf.name}: {exc}")
                continue

            if isinstance(raw, dict) and "data" in raw:
                title = clean_scalar(raw.get("title") or raw.get("name")) or jf.stem
                cleaned_data = clean_reference_obj(raw.get("data"))
                if not cleaned_data:
                    print(f"[SKIP] {folder_name}/{jf.name} (empty data after cleaning; raw={describe_structure(raw.get('data'))})")
                    continue
                doc = {"title": title, "data": cleaned_data}
                written = write_doc_safely(ref_out / jf.name, doc, max_bytes, compact=compact)
                ref_files_written += written
                print(f"[REF]  {jf.name} -> {describe_structure(cleaned_data)}")
            else:
                cleaned = clean_reference_obj(raw)
                if not cleaned:
                    print(f"[SKIP] {folder_name}/{jf.name} (empty payload)")
                    continue
                written = write_doc_safely(ref_out / jf.name, cleaned, max_bytes, compact=compact)
                ref_files_written += written
                print(f"[REF]  {jf.name} -> {describe_structure(cleaned)}")

    # 2. Kosha dictionary folder (preserves original chunk structure under reference/kosha/)
    kosha_dir = repo_dir / "kosha"
    if kosha_dir.is_dir():
        kosha_count = 0
        kosha_bytes = 0
        for kf in sorted(kosha_dir.rglob("*.json"), key=lambda p: natural_key(str(p.relative_to(kosha_dir)))):
            if REF_SKIP_FILE_RE.search(kf.stem):
                continue
            try:
                raw = json.loads(kf.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                print(f"[WARN] Skipping kosha/{kf.relative_to(kosha_dir)}: {exc}")
                continue
            cleaned = clean_reference_obj(raw)
            if not cleaned:
                continue
            rel = kf.relative_to(kosha_dir)
            out_path = ref_out / "kosha" / rel
            written = write_doc_safely(out_path, cleaned, max_bytes, compact=compact)
            ref_files_written += written
            kosha_count += 1
            if out_path.exists():
                kosha_bytes += out_path.stat().st_size
        print(f"[REF]  kosha/ -> {kosha_count} cleaned JSON files ({kosha_bytes / (1024 * 1024):.2f} MB)")

    print(f"Reference files written : {ref_files_written}")
    return ref_files_written


def main():
    parser = argparse.ArgumentParser(description="Extract pure book JSON files and optional reference datasets.")
    parser.add_argument("--repo", required=True, help="Path to cloned upstream data repo.")
    parser.add_argument("--out", required=True, help="Output folder for pure literary book JSONs.")
    parser.add_argument("--ref-out", default="", help="Optional output folder for ashtadhyayi, chhanda, dhatu, and kosha.")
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
    skipped_details = []
    handled_as_ref = {"ashtadhyayi", "chhanda", "dhatu", "kosha"} if args.ref_out else set()

    for folder in sorted(repo_dir.iterdir(), key=lambda p: p.name.lower()):
        if not folder.is_dir():
            continue
        if folder.name.startswith((".", "_")):
            if folder.name not in {".git", ".github"}:
                skipped_folders.append(folder.name)
                skipped_details.append((folder.name, "hidden_or_underscore_dir"))
            continue
        if folder.name.lower() in handled_as_ref:
            continue
        if folder.name.lower() in SKIP_DIRS:
            skipped_folders.append(folder.name)
            skipped_details.append((folder.name, "in_SKIP_DIRS"))
            continue

        matched_files, filtered_files, nested_files = inspect_folder_files(folder)
        if not matched_files:
            skipped_folders.append(folder.name)
            if filtered_files:
                names = ", ".join(p.name for p in filtered_files[:5])
                skipped_details.append((folder.name, f"all_top_json_filtered_by_SKIP_FILE_RE ({names})"))
            elif nested_files:
                sample = ", ".join(str(p.relative_to(folder)) for p in nested_files[:3])
                skipped_details.append((folder.name, f"nested_json_only (count={len(nested_files)}, sample={sample})"))
            else:
                skipped_details.append((folder.name, "no_json_files_found"))
            continue

        valid_parts = []
        file_reject_reasons = []
        for jf in matched_files:
            try:
                raw = json.loads(jf.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                print(f"[WARN] Skipping {jf.relative_to(repo_dir)}: {exc}")
                file_reject_reasons.append(f"{jf.name}: json_error={exc}")
                continue

            is_valid, reason = inspect_book_payload(raw)
            if not is_valid:
                file_reject_reasons.append(f"{jf.name}: {reason}")
                continue

            entries = clean_entries(raw["data"])
            if entries:
                valid_parts.append((jf, raw, entries))
            else:
                file_reject_reasons.append(f"{jf.name}: empty_after_cleaning")

        if not valid_parts:
            skipped_folders.append(folder.name)
            detail = "; ".join(file_reject_reasons[:3]) or "no_valid_parts"
            skipped_details.append((folder.name, detail))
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

    print("\n--- Literary Books Summary ---")
    print(f"Pure books extracted : {total_books}")
    print(f"JSON files written   : {total_files}")
    print(f"Total entries        : {total_entries}")
    print(f"Skipped non-books    : {', '.join(skipped_folders) if skipped_folders else 'none'}")

    if skipped_details:
        print("\n--- Skipped Details ---")
        for fname, reason in skipped_details:
            print(f"  {fname}: {reason}")

    if args.ref_out:
        extract_reference_datasets(repo_dir, Path(args.ref_out).resolve(), max_bytes, compact=args.compact)


if __name__ == "__main__":
    main()
