import json
import csv
import os
import re
import glob
from datetime import datetime

# ── Configuration ──────────────────────────────────────────────────────────────

INPUT_DIR       = "data"
OUTPUT_DIR      = "data"

# Valid categories (anything else is flagged)
VALID_CATEGORIES = {"technology", "worldnews", "sports", "science", "entertainment"}

# Sensible numeric bounds for HackerNews data
SCORE_MIN        = 0
SCORE_MAX        = 100_000
NUM_COMMENTS_MIN = 0
NUM_COMMENTS_MAX = 50_000

# Minimum title length to be considered meaningful
TITLE_MIN_LEN    = 5

# ── Helpers ────────────────────────────────────────────────────────────────────

def find_latest_json(directory: str) -> str | None:
    """
    Find the most recently modified trends_*.json file in `directory`.
    Returns the file path, or None if none found.
    """
    pattern = os.path.join(directory, "trends_*.json")
    files   = glob.glob(pattern)
    # Exclude any already-cleaned files that might end up here
    files   = [f for f in files if "clean" not in os.path.basename(f)]
    if not files:
        return None
    return max(files, key=os.path.getmtime)   # most recently modified


def load_json(path: str) -> list[dict]:
    """Load a JSON file and return the list of records."""
    with open(path, "r", encoding="utf-8") as fp:
        return json.load(fp)


def clean_title(title: str) -> str:
    """
    Normalise a story title:
      - Strip leading/trailing whitespace
      - Collapse internal runs of whitespace to a single space
      - Remove non-printable control characters
    """
    title = title.strip()
    title = re.sub(r"[\x00-\x1f\x7f]", "", title)   # strip control chars
    title = re.sub(r"\s+", " ", title)               # collapse whitespace
    return title


def clean_author(author: str) -> str:
    """Strip whitespace; replace empty/null with 'unknown'."""
    author = (author or "").strip()
    return author if author else "unknown"


def parse_collected_at(raw: str) -> str | None:
    """
    Try to parse the collected_at field as an ISO datetime.
    Returns a normalised ISO string, or None if unparseable.
    Handles both 'YYYY-MM-DDTHH:MM:SS' and 'YYYY-MM-DD HH:MM:SS'.
    """
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            dt = datetime.strptime(raw.strip(), fmt)
            return dt.strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
    return None   # couldn't parse


def validate_and_clean(record: dict, issues: list) -> dict | None:
    """
    Apply all 7 cleaning rules to a single record.

    Returns a cleaned dict, or None if the record should be dropped entirely.
    Appends a human-readable string to `issues` for every fix/rejection.

    Cleaning rules
    ──────────────
    R1  post_id     must be a positive integer; drop if missing/invalid
    R2  title       strip & normalise whitespace; drop if shorter than TITLE_MIN_LEN
    R3  category    must be in VALID_CATEGORIES; drop if not
    R4  score       coerce to int; clamp to [SCORE_MIN, SCORE_MAX]; default 0
    R5  num_comments coerce to int; clamp to [0, NUM_COMMENTS_MAX]; default 0
    R6  author      strip whitespace; replace blank with 'unknown'
    R7  collected_at parse as ISO datetime; drop record if unparseable
    """
    pid = record.get("post_id")

    # R1 — post_id
    try:
        post_id = int(pid)
        if post_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        issues.append(f"DROPPED  post_id={pid!r}: invalid or missing post_id")
        return None

    # R2 — title
    raw_title = record.get("title", "")
    title     = clean_title(str(raw_title))
    if len(title) < TITLE_MIN_LEN:
        issues.append(f"DROPPED  post_id={post_id}: title too short ({len(title)} chars): {title!r}")
        return None
    if title != raw_title:
        issues.append(f"FIXED    post_id={post_id}: normalised title whitespace")

    # R3 — category
    category = str(record.get("category", "")).strip().lower()
    if category not in VALID_CATEGORIES:
        issues.append(f"DROPPED  post_id={post_id}: invalid category {category!r}")
        return None

    # R4 — score
    try:
        score = int(record.get("score", 0))
    except (TypeError, ValueError):
        score = 0
        issues.append(f"FIXED    post_id={post_id}: non-numeric score → 0")
    if not (SCORE_MIN <= score <= SCORE_MAX):
        clamped = max(SCORE_MIN, min(score, SCORE_MAX))
        issues.append(f"FIXED    post_id={post_id}: score {score} clamped to {clamped}")
        score = clamped

    # R5 — num_comments
    try:
        num_comments = int(record.get("num_comments", 0))
    except (TypeError, ValueError):
        num_comments = 0
        issues.append(f"FIXED    post_id={post_id}: non-numeric num_comments → 0")
    if not (NUM_COMMENTS_MIN <= num_comments <= NUM_COMMENTS_MAX):
        clamped = max(NUM_COMMENTS_MIN, min(num_comments, NUM_COMMENTS_MAX))
        issues.append(f"FIXED    post_id={post_id}: num_comments {num_comments} clamped to {clamped}")
        num_comments = clamped

    # R6 — author
    author = clean_author(record.get("author", ""))

    # R7 — collected_at
    collected_at = parse_collected_at(str(record.get("collected_at", "")))
    if collected_at is None:
        issues.append(f"DROPPED  post_id={post_id}: unparseable collected_at {record.get('collected_at')!r}")
        return None

    # ── Derived columns ────────────────────────────────────────────────
    # title_length   : number of characters in the cleaned title
    # engagement_ratio: comments per upvote (how discussion-heavy a post is)
    #                   Guard against division by zero when score == 0.
    title_length     = len(title)
    engagement_ratio = round(num_comments / score, 4) if score > 0 else 0.0

    return {
        "post_id":          post_id,
        "title":            title,
        "category":         category,
        "score":            score,
        "num_comments":     num_comments,
        "author":           author,
        "collected_at":     collected_at,
        # derived
        "title_length":     title_length,
        "engagement_ratio": engagement_ratio,
    }


def remove_duplicates(records: list[dict], issues: list) -> list[dict]:
    """
    Remove records with duplicate post_id values.
    Keeps the first occurrence (highest score after sorting).
    """
    seen     = set()
    unique   = []
    for rec in records:
        pid = rec["post_id"]
        if pid in seen:
            issues.append(f"DROPPED  post_id={pid}: duplicate removed")
        else:
            seen.add(pid)
            unique.append(rec)
    return unique


def save_csv(records: list[dict], path: str) -> None:
    """Write cleaned records to a CSV file."""
    if not records:
        print("  [WARN] No records to save.")
        return

    fieldnames = list(records[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


# ── Main pipeline ───────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("TrendPulse  |  Task 2 — Clean JSON → CSV")
    print("=" * 60)

    # ── Step 1: locate and load the JSON ──────────────────────────────
    print("\n[Step 1] Loading JSON from Task 1 …")
    json_path = find_latest_json(INPUT_DIR)
    if json_path is None:
        print(f"  [ERROR] No trends_*.json found in '{INPUT_DIR}/'. Run Task 1 first.")
        return

    raw_records = load_json(json_path)
    total_raw   = len(raw_records)
    print(f"  Loaded {total_raw} records from {json_path}")

    # ── Step 2: clean each record ──────────────────────────────────────
    print("\n[Step 2] Validating and cleaning records …")
    issues  : list[str]  = []
    cleaned : list[dict] = []

    for rec in raw_records:
        result = validate_and_clean(rec, issues)
        if result is not None:
            cleaned.append(result)

    after_clean = len(cleaned)

    # ── Step 3: remove duplicates ──────────────────────────────────────
    print("\n[Step 3] Removing duplicates …")
    cleaned = remove_duplicates(cleaned, issues)
    after_dedup = len(cleaned)

    # ── Step 4: sort by score descending ──────────────────────────────
    print("\n[Step 4] Sorting by score (descending) …")
    cleaned.sort(key=lambda r: r["score"], reverse=True)

    # ── Step 5: save CSV ───────────────────────────────────────────────
    print("\n[Step 5] Saving to CSV …")
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    date_str = datetime.now().strftime("%Y%m%d")
    csv_path = os.path.join(OUTPUT_DIR, f"trends_clean_{date_str}.csv")
    save_csv(cleaned, csv_path)

    # ── Step 6: cleaning report ────────────────────────────────────────
    dropped  = total_raw - after_clean
    dups     = after_clean - after_dedup
    fixes    = sum(1 for i in issues if i.startswith("FIXED"))

    print("\n" + "=" * 60)
    print("CLEANING REPORT")
    print("=" * 60)
    print(f"  Input records       : {total_raw}")
    print(f"  Dropped (invalid)   : {dropped}")
    print(f"  Duplicates removed  : {dups}")
    print(f"  Fields auto-fixed   : {fixes}")
    print(f"  Output records      : {after_dedup}")
    print(f"  Output file         : {csv_path}")
    print()

    # Per-category counts in final CSV
    from collections import Counter
    cat_counts = Counter(r["category"] for r in cleaned)
    print("  Per-category breakdown:")
    for cat in sorted(cat_counts):
        print(f"    {cat:<15} {cat_counts[cat]} stories")

    # Derived column summary
    avg_title   = sum(r["title_length"] for r in cleaned) / len(cleaned) if cleaned else 0
    avg_engage  = sum(r["engagement_ratio"] for r in cleaned) / len(cleaned) if cleaned else 0
    print()
    print(f"  Avg title length    : {avg_title:.1f} chars")
    print(f"  Avg engagement ratio: {avg_engage:.4f}  (comments per upvote)")

    if issues:
        print(f"\n  Issue log ({len(issues)} entries):")
        for line in issues:
            print(f"    {line}")

    print("=" * 60)
    print(f"\nCleaned {after_dedup} stories. Saved to {csv_path}")
    print("Task 2 complete. Pass the CSV file to Task 3.")


if __name__ == "__main__":
    main()
