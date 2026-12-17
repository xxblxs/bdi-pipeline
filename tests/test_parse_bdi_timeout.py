import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parse_bdi import _read_pdf_text, _read_pdf_text_isolated, parse_brs_daily, parse_day


class PdfReadTimeoutTests(unittest.TestCase):
    @patch("parse_bdi.subprocess.run")
    def test_returns_extracted_text(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="Baltic data", stderr=""
        )

        self.assertEqual(_read_pdf_text_isolated("report.pdf"), "Baltic data")

    @patch("parse_bdi.subprocess.run")
    def test_raises_timeout_error(self, run):
        run.side_effect = subprocess.TimeoutExpired(cmd=["python"], timeout=5)

        with self.assertRaisesRegex(TimeoutError, "exceeded 5s"):
            _read_pdf_text_isolated("report.pdf", timeout_seconds=5)

    @patch("parse_bdi.subprocess.run")
    def test_reports_child_process_failure(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=2, stdout="", stderr="broken PDF\n"
        )

        with self.assertRaisesRegex(RuntimeError, "broken PDF"):
            _read_pdf_text_isolated("report.pdf")


class PdfPageTests(unittest.TestCase):
    @patch("parse_bdi.pdfplumber.open")
    def test_brs_reads_only_date_and_headlines(self, open_pdf):
        path = "reports/BRS DAILY REPORT 14122026.pdf"
        pages = [Mock(), Mock()]
        pages[0].extract_text.return_value = "14 December 2026"
        pages[1].extract_text.return_value = "BDI 3,247 -26"
        open_pdf.return_value.__enter__.return_value.pages = pages
        self.assertEqual(_read_pdf_text(path), "14 December 2026\nBDI 3,247 -26")
        open_pdf.assert_called_once_with(path, pages=[1, 2])
        for page in pages:
            page.close.assert_called_once_with()

    @patch("parse_bdi.pdfplumber.open")
    def test_other_reports_keep_all_pages(self, open_pdf):
        path = "Baltic Capesize Index.pdf"
        pages = [Mock(), Mock(), Mock()]
        for i, page in enumerate(pages):
            page.extract_text.return_value = str(i)
        open_pdf.return_value.__enter__.return_value.pages = pages
        self.assertEqual(_read_pdf_text(path), "0\n1\n2")
        open_pdf.assert_called_once_with(path, pages=None)
        for page in pages:
            page.close.assert_called_once_with()

    @patch("parse_bdi.pdfplumber.open")
    def test_releases_page_on_extraction_error(self, open_pdf):
        page = Mock()
        page.extract_text.side_effect = ValueError("broken page")
        open_pdf.return_value.__enter__.return_value.pages = [page]
        with self.assertRaisesRegex(ValueError, "broken page"):
            _read_pdf_text("index.pdf")
        page.close.assert_called_once_with()


class BrsFallbackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.official = self.folder / "Baltic Dry Index.pdf"
        self.official.touch()
        self.brs = self.folder / "BRS DAILY REPORT 14122026.pdf"
        self.brs.touch()

    @patch("parse_bdi._read_pdf_text_isolated")
    def test_brs_alone_keeps_issue_date_and_close(self, read):
        self.official.unlink()
        read.return_value = "14 December 2026\nBDI 3,247 -26"
        result = parse_day(str(self.folder))
        self.assertEqual(result["date"], "2026-12-14")
        self.assertEqual(result["BDI"], 3247)

    @patch("parse_bdi._read_pdf_text_isolated")
    def test_complete_dedicated_reports_skip_brs(self, read):
        reports = {
            "Baltic Dry Index.pdf": "Baltic Dry Index -26 ↓\n3,247",
            "Baltic Capesize Index.pdf": (
                "Baltic Capesize Index -44 ↓\n5,072\n"
                "Capesize Timecharter Average (C5TC) -401 ↓\n46,003"),
            "Baltic Panamax Index.pdf": (
                "Baltic Panamax Index -48 ↓\n2,473\n"
                "Panamax Timecharter Average (P5TC) -432 ↓\n22,256"),
            "Baltic Supramax Index.pdf": (
                "Baltic Supramax Index 8 ↑\n1,950\n"
                "Supramax Timecharter Average (S11TC) 102 ↑\n24,650\nS10_63 14,000"),
            "Baltic Handysize Index.pdf": (
                "Baltic Handysize Index 7 ↑\n1,163\n"
                "Handysize Timecharter Average (HS7TC) 137 ↑\n20,942"),
        }
        for name in reports:
            (self.folder / name).touch()
        read.side_effect = lambda path: "11/Dec/2026\n" + reports[Path(path).name]
        result = parse_day(str(self.folder), skip_brs_daily_in_folder=True,
                           extra_pdfs=[str(self.brs)])
        self.assertEqual(read.call_count, len(reports))
        self.assertEqual(result["date"], "2026-12-11")
        self.assertEqual(result["BDI"], 3247)
        self.assertEqual(result["C5TC (182)"], 46003)
        self.assertEqual(result["P4TC"], 22256)
        self.assertEqual(result["S10TC"], 24650)
        self.assertEqual(result["S11TC"], 24650)

    def test_missing_field_uses_brs_back_calc_without_overwriting_other_fields(self):
        brs = ("14 December 2026\nBDI 3,247 -26\nBCI 5,072 -44\nBPI 2,473 -48\n"
               "BSI 1,950 8\nBHSI 1,163 7\nC5TC 46,003 -401\nP5TC 22,256 -432\n"
               "S10TC 24,650 102\nHS7TC 20,942 137")
        fallback = parse_brs_daily(brs, back_calc=True)
        for missing in ("BDI", "C5TC (182)", "P4TC", "S10TC", "S11TC", "HS7TC"):
            with self.subTest(missing=missing):
                official = {k: 100 for k in fallback if k != missing}
                matchers = [(self.official.name, Mock(return_value=official), "official"),
                            (self.brs.name, parse_brs_daily, "brs")]
                with patch("parse_bdi.FILE_MATCHERS", matchers), \
                     patch("parse_bdi._read_pdf_text_isolated", side_effect=["10/Dec/2026", brs]):
                    result = parse_day(str(self.folder), brs_back_calc=True)
                self.assertEqual(result["date"], "2026-12-10")
                self.assertEqual(result[missing], fallback[missing])
                for key, value in official.items():
                    self.assertEqual(result[key], value)


if __name__ == "__main__":
    unittest.main()
