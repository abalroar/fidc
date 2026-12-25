"""CSV e Excel completos da carteira: mesmos valores da leitura mês a mês, sem repeti-la por métrica."""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from openpyxl import load_workbook
import pandas as pd

from services.mercado_livre_dashboard import (
    _excel_metric_value,
    _format_wide_value,
    _money_scales_by_metric,
    _num,
    _wide_metric_specs,
    build_full_variable_csv_zip_bytes,
    build_full_variable_excel_export_bytes,
    build_full_variable_export_matrix,
    build_wide_table,
)


def _monthly() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "competencia": ["01/2026", "02/2026", "03/2026"],
            "fund_name": ["FIDC A"] * 3,
            "cnpj": ["11111111000111"] * 3,
            "competencias_disponiveis": [3, 3, 3],
            "pl_total": [100.0, float("nan"), 3_000_000.0],
            "carteira_bruta": ["1.5", None, "sem valor"],
            "pdd_total": [pd.NA, -0.0, 7],
            "subordinacao_total_pct": [10.0, None, 12.345],
            "missing_data_flag": [True, False, None],
            "warnings": ["", "texto", None],
        }
    )


def _outputs(monthly: pd.DataFrame) -> SimpleNamespace:
    return SimpleNamespace(
        consolidated_monthly=monthly, fund_monthly={"11111111000111": monthly},
        metadata={"portfolio_name": "Carteira"}, fund_return_history={}, fund_return_summary={},
    )


class PortfolioDataExportTests(unittest.TestCase):
    def test_num_keeps_the_pandas_conversion(self) -> None:
        for value in (None, float("nan"), pd.NA, pd.NaT, 0, -0.0, 7, True, 1.5, 2**60 + 1, "2.5", " 3 ", "1,5", "", "N/D", float("inf")):
            with self.subTest(value=value):
                expected = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
                self.assertEqual(None if pd.isna(expected) else float(expected), _num(value))
        self.assertIsNone(_num(10**400))

    def test_tables_match_the_month_by_month_reading(self) -> None:
        monthly = _monthly()
        months = [item for _, item in monthly.iloc[::-1].iterrows()]
        labels = ["mar/26", "fev/26", "jan/26"]
        scales = _money_scales_by_metric(monthly)
        with patch.object(pd.DataFrame, "iterrows", side_effect=AssertionError("leitura repetida por métrica")):
            wide = build_wide_table(monthly, scope_name="FIDC A")
            matrix = build_full_variable_export_matrix(monthly)
        for position, spec in enumerate(_wide_metric_specs()):
            values = [item.get(spec["column"]) for item in months]
            with self.subTest(metric=spec["metric"]):
                self.assertEqual(
                    [_format_wide_value(value, unit=spec["unit"], scale=scales.get(spec["column"])) for value in values],
                    wide.loc[position, labels].tolist(),
                )
                expected = [_excel_metric_value(value, unit=spec["unit"]) for value in values]
                actual = [None if pd.isna(value) else value for value in matrix.loc[position, labels]]
                self.assertEqual(expected, actual)

    def test_repeated_and_absent_months_keep_their_rules(self) -> None:
        monthly = pd.concat([_monthly(), _monthly().iloc[[0]].assign(pl_total=250.0)], ignore_index=True)
        matrix = build_full_variable_export_matrix(monthly, period_labels=["jan/26", "dez/25"])
        row = matrix.loc[matrix["Nome"].eq("PL FIDC total")].iloc[0]
        self.assertEqual(250.0, row["jan/26"])  # o último registro do mês prevalece
        self.assertTrue(pd.isna(row["dez/25"]))
        self.assertEqual(
            list(build_full_variable_export_matrix(pd.DataFrame(), period_labels=["jan/26"])["Nome"]), list(matrix["Nome"]),
        )

    def test_excel_cells_keep_format_by_unit_and_column(self) -> None:
        outputs = _outputs(_monthly())
        before = outputs.consolidated_monthly.copy(deep=True)
        payload = build_full_variable_excel_export_bytes(outputs)
        workbook = load_workbook(BytesIO(payload))
        for name in ("Consolidado", "FIDC A"):
            sheet = workbook[name]
            self.assertEqual("E2", sheet.freeze_panes)
            self.assertEqual(sheet.dimensions, sheet.auto_filter.ref)
            self.assertEqual((27, 38, 54, 12, 14, 62), tuple(sheet.column_dimensions[column].width for column in "ABCDEH"))
            for cell in sheet[1]:
                self.assertEqual((True, "00FFFFFF", "00000000", "center"),
                                 (cell.font.bold, cell.font.color.rgb, cell.fill.fgColor.rgb, cell.alignment.horizontal))
            rows = {row[1].value: row for row in sheet.iter_rows(min_row=2)}
            for row in rows.values():
                for index, cell in enumerate(row):
                    self.assertEqual("thin", cell.border.bottom.style)
                    self.assertEqual(index in {0, 2, 7}, bool(cell.alignment.wrap_text))
            formats = {
                "PL FIDC total": '"R$" #,##0.00', "% Subordinação Total": "0.00%",
                "Quantidade de competências disponíveis": "#,##0",
            }
            for metric, number_format in formats.items():
                cell = rows[metric][4]  # mar/26
                self.assertEqual((number_format, "right"), (cell.number_format, cell.alignment.horizontal))
            self.assertTrue(rows["PL FIDC total"][1].font.bold)
            self.assertFalse(rows["PL Sênior"][1].font.bold)
            empty = rows["PL FIDC total"][5]  # fev/26, sem valor
            self.assertEqual((None, "General", None), (empty.value, empty.number_format, empty.alignment.horizontal))
            self.assertEqual("Não", rows["Flag de dado ausente"][5].value)
            self.assertEqual("General", rows["Flag de dado ausente"][5].number_format)
        pd.testing.assert_frame_equal(before, outputs.consolidated_monthly)

    def test_csv_and_excel_carry_the_same_values(self) -> None:
        outputs = _outputs(_monthly())
        workbook = load_workbook(BytesIO(build_full_variable_excel_export_bytes(outputs)))
        with zipfile.ZipFile(BytesIO(build_full_variable_csv_zip_bytes(outputs))) as archive:
            self.assertEqual(["consolidado.csv", "11111111000111_fidc_a.csv"], archive.namelist())
            frame = pd.read_csv(BytesIO(archive.read("consolidado.csv")), encoding="utf-8-sig", dtype=str, keep_default_na=False)
        header, *rows = workbook["Consolidado"].iter_rows(values_only=True)
        self.assertEqual(list(frame.columns), list(header))
        self.assertEqual(frame["Nome"].tolist(), [row[1] for row in rows])
        position = frame["Nome"].tolist().index("% Subordinação Total")
        self.assertAlmostEqual(float(frame.loc[position, "mar/26"]), rows[position][4])


if __name__ == "__main__":
    unittest.main()
