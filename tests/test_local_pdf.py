"""The one bounded PDF reader (step 4.1, R-027)."""

import io
import unittest

from pypdf import PdfWriter

from election_pipeline.parsers.local import pdf


def document(*pages):
    """A small PDF whose pages each print the given lines of text."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    kids = []
    for lines in pages:
        page = 3 + 2 * len(kids)
        kids.append(f"{page} 0 R")
        shown = " T* ".join(f"({line}) Tj" for line in lines)
        stream = f"BT /F1 12 Tf 72 700 Td 14 TL {shown} ET"
        font = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {page + 1} 0 R "
                f"/Resources << /Font << /F1 {font} >> >> >>"
            ).encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode())
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    )
    return bytes(out)


LIMITS = {"max_pages": 5, "max_chars": 10_000}


class PdfTests(unittest.TestCase):
    def test_a_pages_text_and_lines_are_read(self):
        raw = document(["Governor", "Pat   Example 1,234"], ["Page two"])
        found = pdf.pages(raw, "report", **LIMITS)
        self.assertEqual(len(found), 2)
        self.assertIn("Governor", found[0])
        # Spaces collapse and blank lines drop; the lines of every page follow in order.
        self.assertEqual(
            pdf.lines(raw, "report", **LIMITS), ["Governor", "Pat Example 1,234", "Page two"]
        )
        self.assertEqual(len(pdf.pages(raw, "report", first=1, **LIMITS)), 1)
        self.assertEqual(len(pdf.pages(raw, "report", layout=True, **LIMITS)), 2)

    def test_it_reads_only_what_its_limits_allow(self):
        raw = document(["a"], ["b"], ["c"])
        with self.assertRaisesRegex(ValueError, "report: not a PDF"):
            pdf.pages(b"<html></html>", "report", **LIMITS)
        with self.assertRaisesRegex(ValueError, "unexpected page count"):
            pdf.pages(raw, "report", max_pages=2, max_chars=10_000)
        with self.assertRaisesRegex(ValueError, "no pages|unexpected page count"):
            buffer = io.BytesIO()
            PdfWriter().write(buffer)
            pdf.pages(buffer.getvalue(), "report", **LIMITS)
        with self.assertRaisesRegex(ValueError, "text is too large"):
            pdf.pages(document(["x" * 200]), "report", max_pages=5, max_chars=100)
        with self.assertRaisesRegex(ValueError, "too large"):
            pdf.pages(raw, "report", max_bytes=100, **LIMITS)
        encrypted = PdfWriter()
        encrypted.add_blank_page(72, 72)
        encrypted.encrypt("secret")
        buffer = io.BytesIO()
        encrypted.write(buffer)
        with self.assertRaisesRegex(ValueError, "encrypted"):
            pdf.pages(buffer.getvalue(), "report", **LIMITS)

    def test_it_stops_after_the_page_following_the_last_title(self):
        raw = document(["Summary"], ["Detail"], ["Late"], ["Later"])
        # Both titles seen by page 2, so page 3 is read and page 4 is not.
        found = pdf.pages(raw, "report", titles={"Summary", "Detail"}, **LIMITS)
        self.assertEqual(len(found), 3)
        # A title that never appears reads every page.
        self.assertEqual(len(pdf.pages(raw, "report", titles={"Absent"}, **LIMITS)), 4)
        # With no titles, every page.
        self.assertEqual(len(pdf.pages(raw, "report", **LIMITS)), 4)


if __name__ == "__main__":
    unittest.main()
