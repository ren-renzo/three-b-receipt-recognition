
from pathlib import Path
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

# Enable HEIC and HEIF support
register_heif_opener()

# Project directories
BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "dataset" / "raw"
PROCESSED_DIR = BASE_DIR / "dataset" / "processed"

# Create output directory if it does not exist
PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

# Supported image formats
SUPPORTED_FORMATS = {
    ".jpg", ".jpeg", ".png",
    ".heic", ".heif", ".webp"
}

success_count = 0
failed_count = 0

# Process every supported image
for file in sorted(RAW_DIR.iterdir()):

    if not file.is_file():
        continue

    if file.suffix.lower() not in SUPPORTED_FORMATS:
        continue

    try:
        with Image.open(file) as image:

            # Correct image orientation
            image = ImageOps.exif_transpose(image)

            # Convert to RGB
            image = image.convert("RGB")

            # Preserve original filename and extension
            output_path = PROCESSED_DIR / f"{file.name}.png"

            # Save as PNG
            image.save(output_path, format="PNG", compress_level=1)

            success_count += 1

            print(
                f"[SUCCESS] {file.name} -> "
                f"{output_path.name} | "
                f"{image.width}x{image.height}"
            )

    except Exception as error:
        failed_count += 1
        print(f"[FAILED] {file.name}: {error}")

# Display summary
print("\n--- Dataset Preparation Summary ---")
print(f"Successful: {success_count}")
print(f"Failed: {failed_count}")
print(f"Total: {success_count + failed_count}")
