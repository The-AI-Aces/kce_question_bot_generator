"""
Quick manual test for syllabus_parser.py
Run: python test_syllabus_parser.py path/to/your/syllabus.pdf
"""
import sys
from syllabus_parser import process_syllabus_upload, find_or_create_department

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python test_syllabus_parser.py path/to/syllabus.pdf")
        sys.exit(1)

    pdf_path = sys.argv[1]

    with open(pdf_path, "rb") as f:
        file_bytes = f.read()

    # temporary department for testing
    department_id = find_or_create_department("Artificial Intelligence and Data Science", "AD")

    result = process_syllabus_upload(file_bytes, pdf_path, department_id)

    print("\n--- COURSE ---")
    print(result["course_code"], "-", result["course_name"])

    print("\n--- UNITS ---")
    for u in result["units"]:
        print(f"Unit {u['unit_number']}: {u.get('unit_title')} ({u.get('hours')} hrs)")
        for t in u.get("topics", []):
            print(f"   - {t}")

    print("\n--- OUTCOMES (CO -> K-level) ---")
    for co in result["outcomes"]:
        print(f"CO{co['co_number']} (Unit {co['co_number']}): max K{co['max_k_level']} - {co.get('description')}")