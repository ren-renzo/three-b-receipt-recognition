
import json
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
ANNOTATIONS_DIR = ROOT_DIR / "dataset" / "annotations"

files = sorted(ANNOTATIONS_DIR.glob("*.json"))

print("=" * 70)
print("3B RECEIPT ENGINE - DATASET OVERVIEW")
print("=" * 70)

total_items = 0
total_returns = 0

for file in files:

    with open(file, "r", encoding="utf-8-sig") as f:
        data = json.load(f)

    items = len(data.get("items", []))
    returns = len(data.get("returns", []))

    total_items += items
    total_returns += returns

    print(f"\nReceipt ID      : {data['receipt_id']}")
    print(f"Image           : {data['filename']}")
    print(f"Supplier        : {data.get('supplier') or 'Unknown'}")
    print(f"Document Type   : {data['document_type']}")
    print(f"Document Number : {data.get('document_number')}")
    print(f"Page Number     : {data.get('page_number')}")
    print(f"Product Entries : {items}")
    print(f"Return Entries  : {returns}")
    print(f"Verified        : {data['verified']}")
    print("-" * 70)

print("\nDATASET SUMMARY")
print(f"Total Documents : {len(files)}")
print(f"Purchase Entries: {total_items}")
print(f"Return Entries  : {total_returns}")
print(f"Total Entries   : {total_items + total_returns}")
