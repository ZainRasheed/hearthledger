"""Read a statement PDF into Pages. The only module that needs the pdf extra (pdfplumber)."""

from .statement_parser import Page, ParseError


class PasswordNeeded(Exception):
    """The PDF is encrypted and no (or a wrong) password was available."""


def extract_pages(path, password=None):
    try:
        import pdfplumber
    except ImportError as e:  # pragma: no cover - environment problem, not data
        raise ParseError("parse_failed", "pdfplumber is not installed (pip install -r requirements-pdf.txt)") from e
    from pdfminer.pdfdocument import PDFPasswordIncorrect
    from pdfminer.pdfparser import PDFSyntaxError
    from pdfminer.psexceptions import PSException
    from pdfplumber.utils.exceptions import PdfminerException

    try:
        try:
            with pdfplumber.open(path, password=password or "") as pdf:
                return [Page(text=p.extract_text() or "", tables=p.extract_tables() or []) for p in pdf.pages]
        except PdfminerException as wrapped:  # pdfplumber wraps pdfminer's error as args[0]
            inner = wrapped.args[0] if wrapped.args and isinstance(wrapped.args[0], BaseException) else None
            raise (inner or PSException(str(wrapped))) from None
    except PDFPasswordIncorrect as e:
        raise PasswordNeeded("the PDF is encrypted and the password is missing or wrong") from e
    except (PDFSyntaxError, PSException, ValueError, KeyError, TypeError) as e:
        # Broken or non-PDF file. Message names the error type only, never file content.
        raise ParseError("parse_failed", f"not a readable PDF ({type(e).__name__})") from e
