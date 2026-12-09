"""A tiny PDF writer for tests: text lines plus ruled tables (so table extraction finds them).

Synthetic data only. Standard library only.
"""


def _esc(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _page_stream(lines, table, col_widths, top=780, row_h=16, left=30):
    out, y = [], top
    for line in lines:
        out.append(f"BT /F1 9 Tf {left} {y} Td ({_esc(line)}) Tj ET")
        y -= 14
    if table:
        y -= 10
        xs = [left]
        for w in col_widths:
            xs.append(xs[-1] + w)
        y_top = y
        out.append("0.5 w")
        for i, row in enumerate(table):
            y_row = y_top - i * row_h
            for j, cell in enumerate(row):
                if cell:
                    out.append(f"BT /F1 7 Tf {xs[j] + 2} {y_row - 11} Td ({_esc(cell)}) Tj ET")
        for i in range(len(table) + 1):
            yy = y_top - i * row_h
            out.append(f"{xs[0]} {yy} m {xs[-1]} {yy} l S")
        for x in xs:
            out.append(f"{x} {y_top} m {x} {y_top - len(table) * row_h} l S")
    return "\n".join(out).encode("latin-1")


def write_pdf(path, pages, col_widths):
    """pages: list of (text_lines, table_rows)."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    kids, n = [], 4
    for lines, table in pages:
        stream = _page_stream(lines, table, col_widths)
        objs[n] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        objs[n + 1] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {n} 0 R "
                       f"/Resources << /Font << /F1 3 0 R >> >> >>").encode()
        kids.append(f"{n + 1} 0 R")
        n += 2
    objs[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    body, offsets = bytearray(b"%PDF-1.4\n"), {}
    for i in sorted(objs):
        offsets[i] = len(body)
        body += f"{i} 0 obj\n".encode() + objs[i] + b"\nendobj\n"
    xref = len(body)
    body += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for i in sorted(objs):
        body += f"{offsets[i]:010d} 00000 n \n".encode()
    body += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    with open(path, "wb") as f:
        f.write(body)
