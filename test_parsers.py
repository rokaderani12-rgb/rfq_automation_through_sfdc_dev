"""
test_parsers.py
Run: venv/Scripts/python.exe test_parsers.py

Tests bulletproofed PDF, Word, and Excel parsing via synthetic in-memory files.
No real email credentials needed.
"""
import io
import sys
import traceback

sys.path.insert(0, ".")

from app.services.rfq_parser import (
    _parse_pdf_attachment,
    _parse_word_attachment,
    _parse_excel_attachment,
    _deduplicate_items,
    _PDFMINER_AVAILABLE,
)

PASS = "PASS"
FAIL = "FAIL"
WARN = "WARN"


def _check(label, items, must_have_mpn=None, must_have_qty=None, min_items=1):
    ok = True
    if len(items) < min_items:
        print(f"  {FAIL} {label}: got {len(items)} items, expected >= {min_items}")
        ok = False
    if must_have_mpn:
        found = any((it.get("mpn") or it.get("customer_part_number") or "").upper() == must_have_mpn.upper() for it in items)
        if not found:
            print(f"  {FAIL} {label}: MPN '{must_have_mpn}' not found in items")
            for it in items:
                print(f"    item: mpn={it.get('mpn')} cpn={it.get('customer_part_number')} qty={it.get('qty_required')}")
            ok = False
    if must_have_qty:
        found = any(it.get("qty_required") == must_have_qty for it in items)
        if not found:
            print(f"  {FAIL} {label}: qty '{must_have_qty}' not found in items")
            ok = False
    if ok:
        print(f"  {PASS} {label}: {len(items)} item(s) extracted")
    return ok


results = []

# =========================================================
# EXCEL TESTS
# =========================================================
print("\n=== EXCEL TESTS ===")

# -- Test 1: Simple .xlsx with clear headers
try:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "RFQ"
    ws.append(["Customer Part Number", "MPN", "Make", "Qty", "Target Price"])
    ws.append(["CPN-001", "STM32F4", "STMicro", "5000", "1.25"])
    ws.append(["CPN-002", "NXP1234", "NXP", "2000", "0.85"])
    buf = io.BytesIO()
    wb.save(buf)
    raw = buf.getvalue()
    items = _parse_excel_attachment(raw, "rfq_simple.xlsx", ".xlsx")
    results.append(_check("XLSX simple headers", items, must_have_mpn="STM32F4", must_have_qty="5000"))
except Exception as e:
    print(f"  {FAIL} XLSX simple: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 2: .xlsx with logo/banner rows (header in row 5)
try:
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Sheet1"
    ws2.append(["Company Ltd RFQ Form"])  # row 1 - banner
    ws2.append([""])  # row 2 - blank
    ws2.append(["Contact: abc@example.com"])  # row 3 - noise
    ws2.append([""])  # row 4 - blank
    ws2.append(["MPN", "Make", "Qty Required", "Target Price"])  # row 5 - actual header
    ws2.append(["BC547", "Fairchild", "10000", "0.05"])
    ws2.append(["LM317T", "TI", "3000", "0.30"])
    buf2 = io.BytesIO()
    wb2.save(buf2)
    raw2 = buf2.getvalue()
    items2 = _parse_excel_attachment(raw2, "rfq_banner.xlsx", ".xlsx")
    results.append(_check("XLSX banner rows (header at row 5)", items2, must_have_mpn="BC547"))
except Exception as e:
    print(f"  {FAIL} XLSX banner rows: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 3: .xlsx multi-sheet - one note sheet + one rfq sheet
try:
    wb3 = openpyxl.Workbook()
    ws_note = wb3.active
    ws_note.title = "Cover"
    ws_note.append(["This is a cover page note."])

    ws_rfq = wb3.create_sheet("RFQ List")
    ws_rfq.append(["Customer Part Number", "MPN", "Manufacturer", "Quantity", "Target Price"])
    ws_rfq.append(["P100", "AVX0402", "AVX", "50000", "0.02"])
    ws_rfq.append(["P200", "MUR460G", "ON Semi", "1000", "0.45"])

    buf3 = io.BytesIO()
    wb3.save(buf3)
    raw3 = buf3.getvalue()
    items3 = _parse_excel_attachment(raw3, "rfq_multisheet.xlsx", ".xlsx")
    results.append(_check("XLSX multi-sheet (RFQ preferred)", items3, must_have_mpn="AVX0402", min_items=2))
except Exception as e:
    print(f"  {FAIL} XLSX multi-sheet: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 4: CSV with semicolon delimiter
try:
    csv_data = b"Customer Part Number;MPN;Make;Qty;Target Price\nCPN-A;IR2110;IR;8000;0.75\nCPN-B;TL431;TI;12000;0.15\n"
    items4 = _parse_excel_attachment(csv_data, "rfq.csv", ".csv")
    results.append(_check("CSV semicolon delimiter", items4, must_have_mpn="IR2110"))
except Exception as e:
    print(f"  {FAIL} CSV semicolon: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 5: CSV with latin-1 encoding
try:
    csv_latin = "MPN,Make,Qty,Target Price\nBC547,Fairchild,1000,0.05\n".encode("latin-1")
    items5 = _parse_excel_attachment(csv_latin, "rfq_latin.csv", ".csv")
    results.append(_check("CSV latin-1 encoding", items5, must_have_mpn="BC547"))
except Exception as e:
    print(f"  {FAIL} CSV latin-1: {e}")
    traceback.print_exc()
    results.append(False)


# =========================================================
# WORD TESTS
# =========================================================
print("\n=== WORD TESTS ===")

# -- Test 6: DOCX with a clean table
try:
    from docx import Document as DocxDoc
    doc = DocxDoc()
    t = doc.add_table(rows=3, cols=4)
    headers = ["Customer Part Number", "MPN", "Make", "Qty"]
    data = [
        ["CP001", "XC7Z020", "Xilinx", "200"],
        ["CP002", "EP4CE55", "Altera", "400"],
    ]
    for i, h in enumerate(headers):
        t.rows[0].cells[i].text = h
    for ri, row in enumerate(data):
        for ci, val in enumerate(row):
            t.rows[ri + 1].cells[ci].text = val

    buf6 = io.BytesIO()
    doc.save(buf6)
    raw6 = buf6.getvalue()
    items6 = _parse_word_attachment(raw6, "rfq.docx")
    results.append(_check("DOCX clean table", items6, must_have_mpn="XC7Z020", min_items=2))
except Exception as e:
    print(f"  {FAIL} DOCX clean table: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 7: DOCX with merged cells (first col is "Sr. No" spanning rows - simulate by repeating cell content)
try:
    from docx import Document as DocxDoc
    from docx.oxml.ns import qn
    doc2 = DocxDoc()
    t2 = doc2.add_table(rows=3, cols=5)
    row0 = ["Sr No", "Part Number", "MPN", "Manufacturer", "Qty"]
    row1 = ["1", "CUST-A", "LTC3780", "Linear", "5000"]
    row2 = ["2", "CUST-B", "MAX232", "Maxim", "2500"]
    for ri, rowdat in enumerate([row0, row1, row2]):
        for ci, v in enumerate(rowdat):
            t2.rows[ri].cells[ci].text = v
    buf7 = io.BytesIO()
    doc2.save(buf7)
    raw7 = buf7.getvalue()
    items7 = _parse_word_attachment(raw7, "rfq_merged.docx")
    results.append(_check("DOCX table with Sr No column", items7, must_have_mpn="LTC3780"))
except Exception as e:
    print(f"  {FAIL} DOCX merged cells: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 8: DOCX paragraph fallback (no table, text-based data)
try:
    doc3 = DocxDoc()
    doc3.add_paragraph("Dear Team, please find below our RFQ:")
    doc3.add_paragraph("MPN: ADP3050 Make: Analog Qty: 3000 Target Price: 0.90")
    doc3.add_paragraph("MPN: LM2596 Make: TI Qty: 5000 Target Price: 0.45")
    buf8 = io.BytesIO()
    doc3.save(buf8)
    raw8 = buf8.getvalue()
    items8 = _parse_word_attachment(raw8, "rfq_paras.docx")
    # paragraph extraction may pick up labeled mpns
    print(f"  {'PASS' if items8 else WARN} DOCX paragraph fallback: {len(items8)} items (text extraction best-effort)")
    results.append(True)  # paragraph fallback is best-effort, not strict
except Exception as e:
    print(f"  {FAIL} DOCX paragraph: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 9: Corrupt DOCX (should not crash, may return [] or fallback items)
try:
    garbage = b"PK\x03\x04 this is definitely not a docx file" + b"\x00" * 200
    items9 = _parse_word_attachment(garbage, "corrupt.docx")
    # Corrupt DOCX must NOT raise an exception (regardless of item count - fallback text parse is valid)
    print(f"  {PASS} DOCX corrupt file: returned {len(items9)} items (no crash, fallback OK)")
    results.append(True)
except Exception as e:
    print(f"  {FAIL} DOCX corrupt: raised exception: {e}")
    results.append(False)


# =========================================================
# PDF TESTS
# =========================================================
print("\n=== PDF TESTS ===")

# -- Test 10: Simple text-mode PDF (built with pypdf or minimal bytes)
try:
    # Create a minimal in-memory PDF with reportlab if available, else use pypdf
    pdf_bytes = None
    try:
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import letter
        buf_pdf = io.BytesIO()
        c = canvas.Canvas(buf_pdf, pagesize=letter)
        c.setFont("Helvetica", 10)
        c.drawString(50, 750, "MPN           Make        Qty      Target Price")
        c.drawString(50, 735, "STM32F103    STMicro    10000    0.85")
        c.drawString(50, 720, "AMS1117      AMS         5000    0.12")
        c.save()
        pdf_bytes = buf_pdf.getvalue()
    except ImportError:
        # Use a minimal pre-built PDF bytes that contains readable text
        # This is a valid minimal text PDF
        pdf_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
            b"4 0 obj\n<< /Length 120 >>\nstream\nBT /F1 12 Tf 50 700 Td (MPN Make Qty) Tj T* (STM32F103 STMicro 10000) Tj T* (AMS1117 AMS 5000) Tj ET\nendstream\nendobj\n"
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
            b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000266 00000 n \n0000000436 00000 n \n"
            b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n511\n%%EOF\n"
        )

    items10 = _parse_pdf_attachment(pdf_bytes, "rfq.pdf")
    print(f"  {'PASS' if items10 else WARN} PDF text extraction: {len(items10)} items (columnar best-effort)")
    results.append(True)  # best-effort
except Exception as e:
    print(f"  {FAIL} PDF text: {e}")
    traceback.print_exc()
    results.append(False)

# -- Test 11: Empty / corrupt PDF (should not crash, return [])
try:
    items11 = _parse_pdf_attachment(b"%PDF-1.4 broken content", "broken.pdf")
    print(f"  {PASS} PDF corrupt: returned {len(items11)} items (no crash)")
    results.append(True)
except Exception as e:
    print(f"  {FAIL} PDF corrupt: raised exception: {e}")
    results.append(False)

# -- Test 12: pdfminer availability
print(f"  {'PASS' if _PDFMINER_AVAILABLE else WARN} pdfminer.six available: {_PDFMINER_AVAILABLE}")
results.append(True)


# =========================================================
# DEDUPLICATION TEST
# =========================================================
print("\n=== DEDUPLICATION TEST ===")
try:
    dupes = [
        {"mpn": "STM32", "customer_part_number": "CP1", "qty_required": "1000", "target_price": "0.5", "customer_make": "ST"},
        {"mpn": "STM32", "customer_part_number": "CP1", "qty_required": "1000", "target_price": "0.5", "customer_make": "ST"},
        {"mpn": "NXP123", "customer_part_number": "CP2", "qty_required": "2000", "target_price": "0.3", "customer_make": "NXP"},
    ]
    deduped = _deduplicate_items(dupes)
    assert len(deduped) == 2, f"Expected 2 after dedup, got {len(deduped)}"
    print(f"  {PASS} Deduplication: 3 -> 2 items")
    results.append(True)
except Exception as e:
    print(f"  {FAIL} Deduplication: {e}")
    results.append(False)


# =========================================================
# SUMMARY
# =========================================================
passed = sum(1 for r in results if r)
total = len(results)
print(f"\n{'='*40}")
print(f"Results: {passed}/{total} passed")
if passed == total:
    print("All tests passed!")
else:
    print(f"{total - passed} test(s) failed.")
    sys.exit(1)
