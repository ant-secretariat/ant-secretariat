from __future__ import annotations

import unittest
from unittest.mock import patch

from crawling import financials_loader
from crawling.collectors.dart_api import has_data, mask_key
from crawling.collectors.dart_financials import financial_rows
from crawling.tests.test_dart_financials import _raw


class DartApiTest(unittest.TestCase):
    def test_status_codes(self) -> None:
        self.assertTrue(has_data({"status": "000"}, "ctx"))
        self.assertFalse(has_data({"status": "013"}, "ctx"))
        with self.assertRaisesRegex(RuntimeError, "ctx - DART 020"):
            has_data({"status": "020", "message": "요청 제한"}, "ctx")

    def test_mask_key(self) -> None:
        self.assertEqual(mask_key("url?crtfc_key=SECRET&x", "SECRET"), "url?crtfc_key=***&x")
        self.assertEqual(mask_key("no key", None), "no key")


class FinancialRowsRobustnessTest(unittest.TestCase):
    def test_null_values_do_not_raise(self) -> None:
        rows = financial_rows(
            [_raw("11014", "자본총계", "100"), _raw("11014", "매출액", "1", "1", stock_code=None), _raw("11014", None, "1")],
            {"005930"},
        )

        self.assertEqual([(row["account"], row["amount"]) for row in rows], [("total_equity", 100)])

    def test_unreadable_period_skips_only_that_row(self) -> None:
        rows = financial_rows(
            [_raw("11014", "자본총계", "100"), _raw("11014", "부채총계", "50", thstrm_dt="날짜 없음")],
            {"005930"},
        )

        self.assertEqual([row["account"] for row in rows], ["total_equity"])


class FinancialsLoaderTest(unittest.TestCase):
    def test_failed_year_does_not_stop_next_year(self) -> None:
        saved: list[int] = []

        class Client:
            def __init__(self, settings) -> None:
                pass

            def fetch_year(self, corp_codes, year):
                if year == 2024:
                    raise RuntimeError("boom")
                return [_raw("11014", "자본총계", "100", bsns_year=str(year))]

        def fake_upsert(connection, table, rows, key_columns):
            saved.extend(row["fiscal_year"] for row in rows)

        with patch.object(financials_loader, "DartFinancialsClient", Client), \
                patch.object(financials_loader, "upsert", fake_upsert), \
                patch.object(financials_loader, "_targets", lambda connection, all_tickers: {"005930": "00126380"}):
            with self.assertRaisesRegex(SystemExit, "2024"):
                financials_loader.load(None, [2024, 2025], False)

        self.assertEqual(saved, [2025])


class OwnerIncrementalTest(unittest.TestCase):
    TARGETS = {"005930": "00126380", "000660": "00164779", "105560": "00688996"}

    def _main(self, ticker, report_code, rcept_no, fs_div="CFS"):
        return {"stock_code": ticker, "reprt_code": report_code, "rcept_no": rcept_no, "fs_div": fs_div}

    def test_only_new_reports_are_fetched(self) -> None:
        main = [
            self._main("005930", "11013", "R1"), self._main("005930", "11012", "R2"),   # R1 저장됨, R2 새 보고서
            self._main("000660", "11013", "S1"),                                         # 저장됨 → 안 받음
            self._main("105560", "11013", "B1", fs_div="OFS"),                           # 별도만 → 안 받음
        ]
        saved = {("005930", "R1"), ("000660", "S1")}

        self.assertEqual(financials_loader._owner_reports_to_fetch(main, saved, self.TARGETS), {"00126380": {"11012"}})

    def test_third_and_fourth_quarter_go_together(self) -> None:
        main = [self._main("005930", "11014", "Q3"), self._main("005930", "11011", "Q4")]

        # 사업보고서만 새로 나와도 4분기 손익 계산에 필요한 3분기를 같이 받는다
        self.assertEqual(financials_loader._owner_reports_to_fetch(main, {("005930", "Q3")}, self.TARGETS),
                         {"00126380": {"11014", "11011"}})
        # 3분기가 정정되면 4분기도 다시 받는다
        self.assertEqual(financials_loader._owner_reports_to_fetch(main, {("005930", "Q4")}, self.TARGETS),
                         {"00126380": {"11014", "11011"}})

    def test_owners_saved_per_chunk_and_skips_saved_reports(self) -> None:
        targets = {f"{i:06d}": f"C{i:07d}" for i in range(45)}
        calls: list[tuple[int, dict]] = []
        upserts: list[int] = []

        class Client:
            def fetch_owner_income(self, corp_to_ticker, year, reports):
                calls.append((len(corp_to_ticker), reports))
                return []

        main = [self._main(ticker, "11013", f"R{ticker}") for ticker in targets]
        saved = {("000000", "R000000")}     # 한 회사는 이미 받음
        with patch.object(financials_loader, "_owner_saved", lambda connection, year: saved),                 patch.object(financials_loader, "upsert", lambda *a, **k: upserts.append(1)):
            ok = financials_loader._load_owners(None, Client(), targets, 2026, main)

        self.assertTrue(ok)
        self.assertEqual([n for n, _ in calls], [20, 20, 4])     # 44개 회사를 20개씩
        self.assertEqual(len(upserts), 3)                        # 묶음마다 저장
        self.assertNotIn("C0000000", calls[0][1])


if __name__ == "__main__":
    unittest.main()
