import importlib.util
import unittest
from unittest import mock

from hearthledger.statement_parser import ParseError

HAVE_PDF = importlib.util.find_spec("pdfplumber") is not None


@unittest.skipUnless(HAVE_PDF, "pdf extra not installed")
class ErrorMapping(unittest.TestCase):
    def _open_raising(self, exc):
        return mock.patch("pdfplumber.open", side_effect=exc)

    def test_wrapped_password_error_means_password_needed(self):
        from pdfminer.pdfdocument import PDFPasswordIncorrect
        from pdfplumber.utils.exceptions import PdfminerException
        from hearthledger.pdf import PasswordNeeded, extract_pages
        with self._open_raising(PdfminerException(PDFPasswordIncorrect())):
            with self.assertRaises(PasswordNeeded):
                extract_pages("x.pdf")

    def test_wrapped_syntax_error_means_parse_failed(self):
        from pdfminer.pdfparser import PDFSyntaxError
        from pdfplumber.utils.exceptions import PdfminerException
        from hearthledger.pdf import extract_pages
        with self._open_raising(PdfminerException(PDFSyntaxError("No /Root object"))):
            with self.assertRaises(ParseError) as cm:
                extract_pages("x.pdf")
        self.assertEqual(cm.exception.kind, "parse_failed")


if __name__ == "__main__":
    unittest.main()
