"""Reuso da análise entre cliques: só vale enquanto nada que muda o resultado mudou."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from services.portfolio_session_memo import (
    PortfolioSessionMemo, SameObject, discard_session_memo, file_version, session_memo,
)
from services.portfolio_store import PortfolioFund, PortfolioRecord
from tabs import portfolio_page


CNPJ_A, CNPJ_B = "33254370000104", "11222333000181"


def _portfolio(**changes) -> PortfolioRecord:
    values = dict(
        id="p1", name="Carteira",
        funds=(PortfolioFund(cnpj=CNPJ_A, display_name="FIDC A"), PortfolioFund(cnpj=CNPJ_B, display_name="FIDC B")),
        created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
    )
    return PortfolioRecord(**{**values, **changes})


class PortfolioSessionMemoTests(unittest.TestCase):
    def test_same_key_reuses_and_new_key_recomputes(self) -> None:
        memo, calls = PortfolioSessionMemo("p1"), []
        build = lambda: calls.append(1) or object()  # noqa: E731
        first = memo.get("etapa", ("a",), build)
        self.assertIs(first, memo.get("etapa", ("a",), build))
        self.assertIsNot(first, memo.get("etapa", ("b",), build))
        self.assertEqual(2, len(calls))

    def test_keeps_only_the_most_recently_used_entries(self) -> None:
        memo = PortfolioSessionMemo("p1")
        for key in ("a", "b"):
            memo.get("etapa", key, object)
        kept = memo.get("etapa", "a", object)  # "a" volta a ser a mais recente
        memo.get("etapa", "c", object)  # sai "b"
        self.assertIs(kept, memo.get("etapa", "a", object))
        self.assertEqual(["c", "a"], list(memo._stages["etapa"]))

    def test_failure_and_none_are_not_kept(self) -> None:
        memo = PortfolioSessionMemo("p1")
        with self.assertRaises(ValueError):
            memo.get("etapa", "a", lambda: (_ for _ in ()).throw(ValueError("falhou")))
        self.assertIsNone(memo.get("etapa", "a", lambda: None))
        self.assertEqual("ok", memo.get("etapa", "a", lambda: "ok"))

    def test_objects_are_compared_by_identity(self) -> None:
        value = [1]
        self.assertEqual(SameObject(value), SameObject(value))
        self.assertNotEqual(SameObject(value), SameObject([1]))

    def test_other_portfolio_discards_the_previous_results(self) -> None:
        state: dict[str, object] = {}
        memo = session_memo(state, "p1")
        self.assertIs(memo, session_memo(state, "p1"))
        other = session_memo(state, "p2")
        self.assertIsNot(memo, other)
        self.assertIsNot(memo, session_memo(state, "p1"))
        discard_session_memo(state)
        self.assertEqual({}, state)

    def test_file_version_follows_a_rewrite_in_place(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "wide.csv"
            path.write_text("1", encoding="utf-8")
            before = file_version(path)
            path.write_text("2", encoding="utf-8")
            os.utime(path, ns=(before[2] + 1, before[2] + 1))
            self.assertNotEqual(before, file_version(path))
            path.unlink()
            self.assertEqual((str(path), -1, -1), file_version(path))


class LoadFundDashboardsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.results = {}
        for cnpj in (CNPJ_A, CNPJ_B):
            paths = {name: Path(folder.name) / f"{cnpj}_{name}" for name in ("wide_csv_path", "listas_csv_path", "docs_csv_path")}
            for path in paths.values():
                path.write_text("original", encoding="utf-8")
            self.results[cnpj] = {"result": SimpleNamespace(**paths)}
        self.built: list[str] = []
        self.failing: set[str] = set()
        self.memo = PortfolioSessionMemo("p1")

    def _build(self, *, selected_portfolio, results):
        (fund,) = selected_portfolio.funds
        self.built.append(fund.cnpj)
        if fund.cnpj in self.failing:
            return {}, {fund.cnpj: "ValueError: arquivo inválido"}
        return {fund.cnpj: (fund.display_name, Path(results[fund.cnpj]["result"].wide_csv_path).read_text(encoding="utf-8"))}, {}

    def _load(self, portfolio=None):
        self.built.clear()
        with (
            patch.object(portfolio_page.carteira_tab, "_build_loaded_dashboards_by_cnpj", side_effect=self._build),
            patch.object(
                portfolio_page.carteira_tab, "_resolve_portfolio_fund_display_name",
                side_effect=lambda cnpj, results, fallback_name: fallback_name,
            ),
        ):
            return portfolio_page._load_fund_dashboards(self.memo, selected_portfolio=portfolio or _portfolio(), results=self.results)

    def test_unchanged_rerun_builds_nothing(self) -> None:
        first, _ = self._load()
        self.assertEqual([CNPJ_A, CNPJ_B], self.built)
        second, errors = self._load()
        self.assertEqual([], self.built)
        self.assertEqual({}, errors)
        for cnpj in (CNPJ_A, CNPJ_B):
            self.assertIs(first[cnpj], second[cnpj])

    def test_files_rewritten_at_the_same_path_show_the_new_values(self) -> None:
        self._load()
        path = self.results[CNPJ_A]["result"].wide_csv_path
        path.write_text("retificado", encoding="utf-8")
        dashboards, _ = self._load()
        self.assertEqual([CNPJ_A], self.built)  # só o fundo alterado
        self.assertEqual("retificado", dashboards[CNPJ_A][1])

    def test_reload_and_schema_change_rebuild(self) -> None:
        self._load()
        self.results[CNPJ_B] = {"result": SimpleNamespace(**vars(self.results[CNPJ_B]["result"]))}
        self._load()
        self.assertEqual([CNPJ_B], self.built)
        with patch.object(portfolio_page.ime_tab, "DASHBOARD_SCHEMA_VERSION", -1):
            self._load()
        self.assertEqual([CNPJ_A, CNPJ_B], self.built)

    def test_renamed_fund_and_edited_basket_follow_the_portfolio(self) -> None:
        self._load()
        renamed = _portfolio(funds=(PortfolioFund(cnpj=CNPJ_A, display_name="FIDC Novo"),))
        dashboards, _ = self._load(renamed)
        self.assertEqual({CNPJ_A}, set(dashboards))
        self.assertEqual("FIDC Novo", dashboards[CNPJ_A][0])

    def test_failed_fund_reports_the_error_and_is_retried(self) -> None:
        self.failing.add(CNPJ_B)
        for _ in range(2):  # o aviso não some no clique seguinte
            dashboards, errors = self._load()
            self.assertEqual({CNPJ_A}, set(dashboards))
            self.assertEqual({CNPJ_B: "ValueError: arquivo inválido"}, errors)
        self.failing.clear()
        dashboards, errors = self._load()
        self.assertEqual([CNPJ_B], self.built)
        self.assertEqual(({CNPJ_A, CNPJ_B}, {}), (set(dashboards), errors))


if __name__ == "__main__":
    unittest.main()
