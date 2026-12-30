"""Turn PDF/Excel files into evidence blocks: {ID: text}."""
import io
import zipfile

import openpyxl
import pdfplumber
import pypdfium2
import xlrd
from openpyxl.utils import get_column_letter

MAX_BYTES, MAX_PAGES = 25 * 1024 * 1024, 50


class ExtractionError(Exception):
    pass


def extract(name: str, data: bytes, label: str) -> tuple[dict, list]:
    """Return (blocks, warnings). Type is checked by content as well as name."""
    if len(data) > MAX_BYTES:
        raise ExtractionError("File is larger than 25 MB.")
    ext = name.lower().rsplit(".", 1)[-1]
    try:
        if ext == "pdf" and data.startswith(b"%PDF"):
            blocks, warnings = _pdf(data, label)
        elif ext == "xlsx" and data.startswith(b"PK"):
            blocks, warnings = _xlsx(data, label)
        elif ext == "xls" and data.startswith(b"\xd0\xcf"):
            blocks, warnings = _xls(data, label)
        else:
            raise ExtractionError("Unsupported type, or content does not match the name. Use PDF, .xlsx or .xls.")
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"Could not read the file (corrupt or password-protected?): {type(exc).__name__}")
    if not blocks:
        raise ExtractionError("No readable text found. Upload a clearer file.")
    return blocks, warnings


def _pdf(data, label):
    blocks, warnings = {}, []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise ExtractionError("PDF has more than 50 pages.")
        for p, page in enumerate(pdf.pages, 1):
            text = page.extract_text() or ""
            if len(text.strip()) < 30:  # probably scanned
                try:
                    import pytesseract
                    image = pypdfium2.PdfDocument(data)[p - 1].render(scale=300 / 72).to_pil()
                    text = pytesseract.image_to_string(image)
                    warnings.append(f"Page {p} was read by OCR. Check money, quantities and dates.")
                except Exception:
                    warnings.append(f"Page {p} is unreadable: OCR failed (is Tesseract installed?).")
            for n, line in enumerate(filter(str.strip, text.splitlines()), 1):
                blocks[f"{label}:p{p}:l{n}"] = line
    return blocks, warnings


def _xlsx(data, label):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > 100 * 1024 * 1024:
            raise ExtractionError("Workbook expands to more than 100 MB.")
    values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    formulas = openpyxl.load_workbook(io.BytesIO(data))
    blocks, warnings = {}, []
    for ws in values.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                formula = formulas[ws.title][cell.coordinate].value
                if cell.value is None:
                    if str(formula).startswith("="):
                        warnings.append(f"{ws.title}!{cell.coordinate}: formula has no saved value.")
                    continue
                hidden = (ws.sheet_state != "visible" or ws.row_dimensions[cell.row].hidden
                          or ws.column_dimensions[cell.column_letter].hidden)
                if hidden:
                    warnings.append(f"Hidden content included: {ws.title}!{cell.coordinate}")
                # number_format keeps currency symbols that the raw value lacks
                fmt = f" [format {cell.number_format}]" if any(s in cell.number_format for s in "$€£%") else ""
                blocks[f"{label}:{ws.title}!{cell.coordinate}"] = f"{cell.value}{fmt}" + (" (hidden)" if hidden else "")
    return blocks, warnings


def _xls(data, label):
    book = xlrd.open_workbook(file_contents=data)
    blocks = {}
    for ws in book.sheets():
        for r in range(ws.nrows):
            for c in range(ws.ncols):
                if ws.cell_value(r, c) != "":
                    blocks[f"{label}:{ws.name}!{get_column_letter(c + 1)}{r + 1}"] = str(ws.cell_value(r, c))
    return blocks, ["Legacy .xls: check hidden cells, dates and percentages against the original."]
