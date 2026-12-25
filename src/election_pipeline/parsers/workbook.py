"""Bounded, read-only XLSX values reader. Formula cells are never evaluated."""

import io
import re
import zipfile
from decimal import Decimal
from pathlib import PurePosixPath

from election_pipeline.parsers.readers import xml

EXPONENT = r"[0-9](\.[0-9]{1,15})?[eE]\+?[0-9]{1,2}"  # a number in exponent form: 2.280413e6


class Workbook:
    def __init__(self, raw, settings, max_entries=500):
        """``max_entries``: the workbook's zip entries allowed; a workbook of hundreds of
        sheets (New York's certified results, three entries a sheet) names its own."""
        self.archive = zipfile.ZipFile(io.BytesIO(raw))
        self.settings = settings
        entries = self.archive.infolist()
        names = [e.filename for e in entries]
        if (
            len(entries) > max_entries
            or len(names) != len(set(names))
            or sum(e.file_size for e in entries) > settings.max_uncompressed_bytes
        ):
            raise ValueError("Workbook exceeds its entry/uncompressed budget or duplicates names")
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in entry.filename
                or entry.flag_bits & 1
            ):
                raise ValueError("Unsafe workbook entry")
        self.shared = []
        if "xl/sharedStrings.xml" in names:
            root = xml(self.archive.read("xl/sharedStrings.xml"))
            self.shared = [
                "".join(n.text or "" for n in item.iter("t")) for item in root.findall("si")
            ]
        relations = xml(self.archive.read("xl/_rels/workbook.xml.rels"))
        targets = {}
        for relation in relations:
            if relation.get("TargetMode") == "External":
                raise ValueError("External workbook relationships are unsupported")
            identity = relation.get("Id")
            if identity in targets:
                raise ValueError("Duplicate workbook relationship")
            target = relation.get("Target", "")
            targets[identity] = target.lstrip("/") if target.startswith("/xl/") else "xl/" + target
        book = xml(self.archive.read("xl/workbook.xml"))
        self.sheets = {}
        for sheet in book.findall("sheets/sheet"):
            name = sheet.get("name")
            if name in self.sheets:
                raise ValueError("Duplicate workbook sheet")
            identity = sheet.get(
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            )
            self.sheets[name] = targets[identity]

    def close(self):
        self.archive.close()

    def rows(self, sheet, max_rows=1000, decimals=False, sums=False, exponents=False, shares=False):
        """The sheet's rows; one past ``max_rows`` (and the CSV row budget) is refused.
        Most official sheets are a few hundred rows; Alabama's one-sheet export is not.
        Numbers must be integers; with ``decimals`` a decimal number is kept as its text
        (Alabama's statistics sheet dates each county's update as an Excel serial). With
        ``exponents`` a whole number stored in exponent form (``2.280413e6``, as California's
        Statement of Vote export stores its largest counts) is read exactly; one that is not
        whole is refused. With ``shares`` a number that is not an integer (a share, maybe in
        exponent form, as Ohio's canvass prints its Percentage row and turnout) is kept as its
        text, which the caller must not count.
        Formulas are refused; with ``sums`` a ``SUM(...)`` of a range or of listed cells, an
        addition of cells, a copy of one cell or a ratio of two cells gives its stored value
        (New Hampshire's TOTALS rows, Maine's county and statewide totals and percent row,
        New York's totals by candidate), which the caller must check against the rows."""
        root = xml(self.archive.read(self.sheets[sheet]))
        rows = []
        ratios = {}
        previous_row = 0
        for node in root.findall("sheetData/row"):
            number = int(node.get("r"))
            if number <= previous_row:
                raise ValueError("Unordered/excessive workbook rows")
            previous_row = number
            # Formatted but empty rows past the data hold no values and count for nothing.
            if all(
                cell.find("v") is None and cell.get("t") != "inlineStr"
                for cell in node.findall("c")
            ):
                continue
            if number > min(self.settings.max_csv_rows, max_rows):
                raise ValueError("Unordered/excessive workbook rows")
            values = {}
            for cell in node.findall("c"):
                match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d*)", cell.get("r", ""))
                formula = cell.find("f")
                ratio = False
                if formula is not None and sums and cell.get("t") in (None, "n"):
                    # A shared formula's later cells name only its group ("si").
                    text = formula.text or ""
                    cell_ref = r"[A-Z]{1,3}[0-9]+"
                    if text and formula.get("t") == "shared":
                        ratios[formula.get("si")] = bool(
                            re.fullmatch(rf"{cell_ref}/{cell_ref}", text)
                        )
                    if re.fullmatch(rf"{cell_ref}/{cell_ref}", text) or (
                        not text and ratios.get(formula.get("si"))
                    ):
                        # A ratio's stored value (a share, maybe in exponent form) is
                        # kept as its text; the caller must not count it.
                        ratio = True
                    elif not (
                        re.fullmatch(rf"SUM\({cell_ref}:{cell_ref}\)", text)
                        or re.fullmatch(rf"SUM\({cell_ref}(,{cell_ref})*\)", text)
                        or re.fullmatch(rf"{cell_ref}(\+{cell_ref})+", text)
                        or re.fullmatch(cell_ref, text)
                        or (not text and formula.get("t") == "shared")
                    ):
                        raise ValueError("Unsupported workbook formula")
                    formula = None
                if not match or int(match[2]) != number or formula is not None:
                    raise ValueError("Invalid workbook cell address or formula")
                column = 0
                for character in match[1]:
                    column = column * 26 + ord(character) - ord("A") + 1
                if column > 512 or column in values:
                    raise ValueError("Duplicate/excessive workbook column")
                value = cell.findtext("v")
                kind = cell.get("t")
                if kind == "s":
                    if value is None or not value.isdecimal() or int(value) >= len(self.shared):
                        raise ValueError("Invalid workbook shared-string index")
                    value = self.shared[int(value)]
                elif kind == "inlineStr":
                    value = "".join(n.text or "" for n in cell.findall("is/t"))
                elif kind not in (None, "n"):
                    raise ValueError("Unsupported workbook cell type")
                elif value is not None:
                    if (ratio or shares) and re.fullmatch(
                        r"[0-9]+\.[0-9]+(E-?[0-9]+)?|[0-9]+E-[0-9]+", value
                    ):
                        pass
                    elif ratio and re.fullmatch(r"[0-9]+(\.[0-9]+)?(E-?[0-9]+)?", value):
                        pass
                    elif decimals and re.fullmatch(r"[0-9]+\.[0-9]+", value):
                        pass
                    elif exponents and re.fullmatch(EXPONENT, value):
                        exact = Decimal(value)
                        if exact != exact.to_integral_value():
                            raise ValueError("Expected an integer workbook number")
                        value = int(exact)
                    elif not re.fullmatch(r"[0-9]+", value):
                        raise ValueError("Expected an integer workbook number")
                    else:
                        value = int(value)
                values[column] = value
            while len(rows) < number:
                rows.append([])
            rows[number - 1] = [values.get(i) for i in range(1, max(values, default=0) + 1)]
        return rows
