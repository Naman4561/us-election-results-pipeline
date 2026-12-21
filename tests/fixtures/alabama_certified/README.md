# Alabama certified results (transcription)

`certified-results.csv` is the operator's transcription of the State Canvassing Board's certified
results for the Nov 3, 2026 general election (certified Nov 23, 2026; "Certified by the State
Canvassing Board", pages 1-30 of the 206-page scanned PDF: Governor, U.S. Senate, U.S. House
districts 1-7, county by county).

The PDF is a scan, so the numbers were read from page images by hand. Each table was checked
before it was kept: every candidate's county rows add up to the table's Total row exactly
(Governor 806,868 / 872,910 / 5,924; Senate 759,018 / 918,207 / 2,042; House districts the same
way), and the pipeline's own reader checks them again on import (`parsers/certified.py`).
