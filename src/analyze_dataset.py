
from pathlib import Path
from PIL import Image
from collections import Counter
import csv
import hashlib

# Project directories
BASE_DIR = Path(__file__).resolve().parent.parent
DATASET_DIR = BASE_DIR / "dataset"
PROCESSED_DIR = DATASET_DIR / "processed"
METADATA_PATH = DATASET_DIR / "metadata.csv"

# Get all processed PNG images
files = sorted(PROCESSED_DIR.glob("*.png"))

# Store previous metadata to preserve manual annotations
previous_metadata = {}

if METADATA_PATH.exists():
    with open(
        METADATA_PATH, "r", encoding="utf-8-sig", newline=""
    ) as csv_file:
        for row in csv.DictReader(csv_file):
            previous_metadata[row["filename"]] = row

# Track dataset information
records = []
seen_hashes = {}
orientation_counts = Counter()
duplicate_count = 0
failed_count = 0

# Continue existing receipt IDs
next_id = max(
    (
        int(row["receipt_id"].split("_")[-1])
        for row in previous_metadata.values()
    ),
    default=0
) + 1

print(f"Found {len(files)} processed images.\n")

for index, file in enumerate(files, start=1):

    try:
        with Image.open(file) as image:
            image.load()

            width, height = image.size

            # Determine image orientation
            if height > width:
                orientation = "portrait"
            elif width > height:
                orientation = "landscape"
            else:
                orientation = "square"

            # Generate hash from decoded image pixels
            hasher = hashlib.sha256()
            hasher.update(f"{width}x{height}:RGB".encode())
            hasher.update(image.convert("RGB").tobytes())
            image_hash = hasher.hexdigest()

        # Calculate file size
        file_size = file.stat().st_size / (1024 * 1024)

        # Preserve existing receipt ID
        previous = previous_metadata.get(file.name, {})

        receipt_id = previous.get("receipt_id")

        if not receipt_id:
            receipt_id = f"receipt_{next_id:03d}"
            next_id += 1

        # Check for identical decoded images
        duplicate_of = seen_hashes.get(image_hash, "")

        if duplicate_of:
            duplicate_count += 1
        else:
            seen_hashes[image_hash] = receipt_id

        orientation_counts[orientation] += 1

        # Build metadata record
        record = {
            "receipt_id": receipt_id,
            "filename": file.name,
            "width": width,
            "height": height,
            "orientation": orientation,
            "file_size_mb": round(file_size, 2),
            "sha256": image_hash,
            "duplicate_of": duplicate_of,

            # Manually inspected fields
            "supplier": previous.get("supplier", ""),
            "layout_type": previous.get("layout_type", ""),
            "text_type": previous.get("text_type", ""),
            "image_quality": previous.get("image_quality", ""),
            "product_count": previous.get("product_count", ""),
            "annotation_status": previous.get(
                "annotation_status", "pending"
            ),
            "notes": previous.get("notes", "")
        }

        records.append(record)

        print(
            f"[{index}/{len(files)}] "
            f"{receipt_id} | {file.name} | "
            f"{width}x{height} | {orientation} | "
            f"{file_size:.2f} MB"
        )

        if duplicate_of:
            print(f"  [DUPLICATE] Matches {duplicate_of}")

    except Exception as error:
        failed_count += 1
        print(f"[FAILED] {file.name}: {error}")

# Save metadata to CSV
if records:

    temp_path = METADATA_PATH.with_suffix(".tmp")

    with open(
        temp_path, "w", newline="", encoding="utf-8-sig"
    ) as csv_file:

        writer = csv.DictWriter(
            csv_file,
            fieldnames=list(records[0].keys())
        )

        writer.writeheader()
        writer.writerows(records)

    temp_path.replace(METADATA_PATH)

# Display dataset summary
print("\n--- Dataset Analysis Summary ---")
print(f"Total images: {len(files)}")
print(f"Analyzed: {len(records)}")
print(f"Failed: {failed_count}")
print(f"Portrait: {orientation_counts['portrait']}")
print(f"Landscape: {orientation_counts['landscape']}")
print(f"Square: {orientation_counts['square']}")
print(f"Exact duplicates: {duplicate_count}")
print(
    f"Unique analyzed images: "
    f"{len(records) - duplicate_count}"
)

if records:
    print(f"\nMetadata saved to: {METADATA_PATH}")
