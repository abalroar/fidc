import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services import documentary_facts as facts
from services.documentary_facts_catalog import ROW_BY_ID, ROWS, rows_for_types
from services.documentary_facts_validation import check_answer, copied_sequence, numbers_in, unsupported_names, unsupported_numbers


def _fact(display, value=None, status="confirmed", basis=""):
    payload = {"display": display, "status": status,
               "sources": [{"kind": "Regulamento", "date": "01/01/2026", "page": 3, "clause": "cl. 4.1", "excerpt": display}]}
    if value is not None:
        payload["value"] = value
    if basis:
        payload["basis"] = basis
    return payload


def _absent(display="Não prevista"):
    return {"display": display, "status": "absent", "reason": "sem previsão", "sources": []}


def _portfolio(*cnpjs):
    return SimpleNamespace(id="p", name="Carteira", funds=[SimpleNamespace(cnpj=c, display_name=f"Alfa {c[-2:]}") for c in cnpjs])


class _Store:
    """Temporary facts and IME folders patched into the module."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.facts_dir, self.ime_dir = root / "facts", root / "ime"
        self.facts_dir.mkdir()
        self.ime_dir.mkdir()
        self._patches = [patch.object(facts, "FACTS_DIR", self.facts_dir), patch.object(facts, "IME_DIR", self.ime_dir)]
        for item in self._patches:
            item.start()
        self._clear()
        return self

    def __exit__(self, *exc):
        for item in self._patches:
            item.stop()
        self._clear()
        self._tmp.cleanup()

    @staticmethod
    def _clear():
        for cached in (facts._load, facts._ime_values, facts._peer_index):
            cached.cache_clear()

    def fund(self, cnpj, fund_type, rows, approved=True):
        payload = {"schema_version": 1, "cnpj": cnpj, "name": f"FUNDO {cnpj}", "fund_type": fund_type,
                   "facts": {"fund_type": {"display": fund_type, "status": "confirmed", "sources": []}, **rows},
                   "leitura": f"Leitura {cnpj}", "documents": {}, "validation": {"approved": approved, "issues": []}}
        (self.facts_dir / f"{cnpj}.json").write_text(json.dumps(payload, ensure_ascii=False))

    def ime(self, cnpj, competence, values):
        (self.ime_dir / f"{cnpj}_{competence}.json").write_text(json.dumps({"status": "parsed", "values": values}))


class ValidationTests(unittest.TestCase):
    def test_numbers_and_names_must_come_from_the_cited_passage(self):
        passage = "o saldo devido pelo mesmo Devedor não deverá exceder R$ 150.000,00 (cento e cinquenta mil reais); Parati Crédito"
        self.assertEqual(unsupported_numbers("R$ 150 mil", passage), [])
        self.assertEqual(unsupported_numbers("R$ 200 mil", passage), ["200000"])
        self.assertEqual(unsupported_names("Parati CFI", passage), [])
        self.assertEqual(unsupported_names("Banco Itaú Unibanco", passage), ["Banco", "Unibanco"])
        self.assertEqual(numbers_in("40% na 1ª integralização"), [40.0])

    def test_answers_cannot_copy_clauses_use_gap_phrases_or_exceed_the_cell(self):
        row = ROW_BY_ID["eligibility"]
        passage = "a Classe somente poderá adquirir os Direitos Creditórios que atendam cumulativamente aos seguintes critérios"
        copied = "a Classe somente poderá adquirir os Direitos Creditórios que atendam"
        self.assertTrue(copied_sequence(copied, passage))
        self.assertTrue(any("cópia literal" in p for p in check_answer(row, copied, "confirmed", [{"excerpt": passage}], "")))
        self.assertTrue(any("frase de lacuna" in p for p in check_answer(row, "Síntese pendente", "confirmed", [{"excerpt": "x"}], "")))
        self.assertTrue(any("caracteres" in p for p in check_answer(row, "x" * 91, "confirmed", [{"excerpt": "x" * 91}], "")))
        self.assertTrue(any("motivo" in p for p in check_answer(row, "n/d", "nd", [], "")))

    def test_modules_follow_fund_types(self):
        consignado = {row.id for row in rows_for_types({"Consignado privado"})}
        fic = {row.id for row in rows_for_types({"FIC"})}
        self.assertIn("age_limit", consignado)
        self.assertNotIn("investee", consignado)
        self.assertIn("investee", fic)
        self.assertNotIn("age_limit", fic)
        self.assertLessEqual({row.id for row in ROWS if row.module == "core"}, consignado & fic)


class ViewTests(unittest.TestCase):
    def test_side_by_side_moves_identical_rows_and_monitors_the_ime(self):
        with _Store() as store:
            store.fund("11111111000111", "Consignado privado", {
                "sub_senior": _fact("5% · subord./PL", 5, basis="jr/PL"), "admin_fee": _fact("0,10% a.a."), "perf_fee": _absent()})
            store.fund("22222222000122", "Consignado privado", {
                "sub_senior": _fact("1% · subord./PL", 1, basis="jr/PL"), "admin_fee": _fact("0,05% a.a."), "perf_fee": _absent()})
            for cnpj, sub in (("11111111000111", 8.0), ("22222222000122", 3.0)):
                store.ime(cnpj, "202608", {"net_asset_value": 100.0, "subordinated_quotas": sub,
                                           "subordinated_and_mezzanine_quotas": sub, "credit_rights": 95.0, "pdd": 5.0})
            view = facts.build_view(_portfolio("11111111000111", "22222222000122"))
        self.assertEqual((view.layout, view.competence), ("side_by_side", "202608"))
        protection = next(s for s in view.sections if s.title == "Estrutura e proteção")
        rows = dict(protection.rows)
        self.assertEqual(rows["Subordinação mínima da sênior"], ["5% · subord./PL", "1% · subord./PL"])
        self.assertEqual(rows["↳ Folga sobre o mínimo"], ["+3,0 p.p.", "+2,0 p.p."])
        costs = next(s for s in view.sections if s.title == "Custos e remuneração")
        self.assertTrue(any("Taxa de performance" in note for note in costs.common))
        self.assertTrue(any("de 1% (Alfa 22) a 5% (Alfa 11)" in note for note in protection.differences))

    def test_older_or_unmatched_document_keeps_terms_but_does_not_generate_a_cushion(self):
        from services.regulation_versions import RegulationStatus
        key = "44444444000140"
        with _Store() as store:
            store.fund(key, "Consignado privado", {"sub_senior": _fact("5%", 5, basis="jr/PL")})
            store.ime(key, "202608", {"net_asset_value": 100.0, "subordinated_quotas": 10.0})
            for version in (RegulationStatus(key, read="2026-01-01", latest="2026-06-01", latest_id=2),
                            RegulationStatus(key, read="2026-09-01", latest_id=3, matched=True),
                            RegulationStatus(key, read="2026-01-01", latest_id=2, matched=True)):
                with patch("services.regulation_versions.portfolio_regulation_status", return_value=(version,)):
                    view = facts.build_view(_portfolio(key))
                    rows = dict(next(s for s in view.sections if s.title == "Estrutura e proteção").rows)
                    self.assertEqual(rows["Subordinação mínima da sênior"][0], "5%")
                    self.assertNotIn("↳ Folga sobre o mínimo", rows)
                    self.assertTrue(any(p["row"].startswith("Informe mensal") for p in view.pending))

    def test_common_month_requires_every_fund_and_cannot_postdate_the_requested_end(self):
        key = "44444444000140"
        with _Store() as store:
            store.fund(key, "Consignado privado", {})
            store.ime(key, "202608", {"net_asset_value": 100.0})
            self.assertIsNone(facts.common_competence([key, "11111111000111"]))
            positions = {key: {"202607": {"net_asset_value": 90.0}}}
            self.assertEqual(facts.build_view(_portfolio(key), positions).competence, "202607")
        rule = _fact("50%", 50)
        base = {"net_asset_value": 100.0, "credit_rights": 60.0}
        self.assertIsNone(facts.observe("allocation", rule, base, "Crédito").headroom)
        self.assertEqual(facts.observe("allocation", rule, dict(base, pdd=0.), "Crédito").headroom, 10.)

    def test_cushion_compares_the_same_tranches_as_the_rule(self):
        base = {"net_asset_value": 100.0, "senior_quotas": 62.0, "subordinated_and_mezzanine_quotas": 38.0,
                "mezzanine_quotas": 27.0, "subordinated_quotas": 11.0}
        rule = _fact("Mez. B + júnior ≥ 16,67% do PL", 16.67, basis="mez inf.+jr/PL")
        observation = facts.observe("sub_mezz", rule, base, "Duplicatas")
        self.assertIsNone(observation.headroom)
        self.assertIn("não separa", observation.note)
        same = facts.observe("sub_mezz", _fact("5% · júnior/PL", 5, basis="jr/PL"), base, "Duplicatas")
        self.assertAlmostEqual(same.headroom, 6.0)

    def test_senior_ratio_above_one_hundred_is_compared_with_the_same_ratio(self):
        base = {"net_asset_value": 103.3, "senior_quotas": 100.0, "subordinated_and_mezzanine_quotas": 3.3, "subordinated_quotas": 3.3}
        observation = facts.observe("sub_senior", _fact("PL/sênior ≥ 101,52%", 101.52, basis="PL/sr"), base, "Cartão")
        self.assertAlmostEqual(observation.headroom, 1.78, places=2)

    def test_no_mezzanine_balance_means_no_mezzanine_headroom(self):
        base = {"net_asset_value": 100., "senior_quotas": 35., "subordinated_and_mezzanine_quotas": 65.,
                "subordinated_quotas": 65.}
        rule = _fact("20% se houver mezanino", 20, basis="jr/PL")
        comparison = facts.observe("sub_mezz", rule, base, "Duplicatas")
        self.assertEqual(comparison.state, "sem saldo de mezanino")
        self.assertIsNone(comparison.headroom)
        self.assertEqual(facts.observe("sub_senior", rule, base, "Duplicatas").headroom, 45.)

    def test_one_class_has_no_cushion(self):
        base = {"net_asset_value": 100.0, "senior_quotas": 100.0, "subordinated_and_mezzanine_quotas": 0.0, "subordinated_quotas": 0.0}
        observation = facts.observe("sub_senior", _fact("10%", 10, basis="jr/PL"), base, "Duplicatas")
        self.assertIsNone(observation.headroom)
        self.assertEqual(observation.state, "classe única")

    def test_inconsistent_layers_never_imply_headroom_but_do_not_hide_allocation(self):
        values = {"net_asset_value": 100., "senior_quotas": 84.5, "subordinated_and_mezzanine_quotas": 19.5,
                  "subordinated_quotas": 10., "credit_rights": 94., "pdd": 1.}
        for key in ("sub_senior", "sub_mezz"):
            hit = facts.observe(key, _fact("15% do PL", 15), values, "Veículos")
            self.assertIn("sem conciliação", hit.state)
            self.assertIsNone(hit.observed)
            self.assertIsNone(hit.headroom)
        allocation = facts.observe("allocation", _fact("50% do PL", 50), values, "Veículos")
        self.assertEqual(allocation.headroom, 43.)

    def test_coverage_protection_is_not_compared_with_the_ime(self):
        with _Store() as store:
            store.fund("33333333000133", "Energia solar", {"sub_senior": _fact("Cobertura sênior ≥ 133,3%", 133.3, basis="cobertura")})
            store.ime("33333333000133", "202609", {"net_asset_value": 100.0, "subordinated_and_mezzanine_quotas": 20.0})
            fact = facts.load_facts("33333333000133")["facts"]["sub_senior"]
            observation = facts.observe("sub_senior", fact, facts._ime_values("33333333000133", "202609"), "Energia solar")
        self.assertIsNone(observation.observed)
        self.assertIn("cobertura", observation.note)
        self.assertEqual(facts._unit_kind("Cobertura sênior ≥ 133,3%"), "cov")

    def test_single_fund_uses_peers_and_baskets_wait_for_every_fund(self):
        with _Store() as store:
            for index, value in enumerate((5, 10, 15, 20)):
                store.fund(f"4444444400014{index}", "FIC", {"allocation": _fact(f"≥ {value}% do PL", value)})
            view = facts.build_view(_portfolio("44444444000140"))
            store.fund("55555555000155", "FIC", {}, approved=False)
            ready_pair = facts.portfolio_ready(_portfolio("44444444000140", "44444444000141"))
            pending = facts.portfolio_ready(_portfolio("44444444000140", "55555555000155"))
            missing = facts.portfolio_ready(_portfolio("44444444000140", "66666666000166"))
        self.assertEqual((view.layout, view.peers_label), ("single", "Pares: FIC"))
        allocation = dict(next(s for s in view.sections if s.title == "Elegibilidade e concentração").rows)["Alocação mínima em DC"]
        self.assertTrue(allocation[1].startswith("mediana 15%") and allocation[1].endswith("n=3"))
        self.assertTrue(ready_pair)
        self.assertFalse(pending)
        self.assertFalse(missing)

    def test_pl_over_senior_peers_are_not_pooled_with_subordination_shares(self):
        with _Store() as store:
            for index, value in enumerate((10, 20, 30)):
                store.fund(f"8888888800018{index}", "Veículos", {"sub_senior": _fact(f"{value}% · subord./PL", value, basis="jr/PL")})
            store.fund("88888888000189", "Veículos", {"sub_senior": _fact("PL/sênior ≥ 125%", 125, basis="PL/sr")})
            view = facts.build_view(_portfolio("88888888000180"))
        protection = dict(next(s for s in view.sections if s.title == "Estrutura e proteção").rows)
        self.assertEqual(protection["Subordinação mínima da sênior"][1], "pares insuficientes")

    def test_large_baskets_use_the_transposed_layout(self):
        cnpjs = [f"7777777700{index:04d}" for index in range(10)]
        with _Store() as store:
            for cnpj in cnpjs:
                store.fund(cnpj, "Crédito pessoal", {"admin_fee": _fact("0,10% a.a.")})
            view = facts.build_view(_portfolio(*cnpjs))
        self.assertEqual(view.layout, "transposed")
        self.assertEqual(len(view.transposed), 10)
        self.assertIn("Taxa de administração", view.transposed[0])


class PublishedFactsTests(unittest.TestCase):
    def test_conflicting_limits_keep_the_reported_position_without_implying_compliance(self):
        values = {"net_asset_value": 100., "credit_rights": 95., "pdd": 5.,
                  "senior_quotas": 80., "subordinated_and_mezzanine_quotas": 20.}
        for cnpj, key, expected in (("39669950000149", "allocation", 90.),
                                    ("52200741000110", "allocation", 90.),
                                    ("60598366000136", "sub_senior", 20.),
                                    ("57532556000146", "sub_senior", 20.)):
            with self.subTest(cnpj=cnpj):
                payload = facts.load_facts(cnpj)
                fact = payload["facts"][key]
                self.assertTrue(fact["limit_conflict"])
                self.assertIsNone(fact.get("value"))
                observed = facts.observe(key, fact, values, payload["fund_type"])
                self.assertEqual(observed.observed, expected)
                self.assertIsNone(observed.headroom)
                self.assertIn("extenso", observed.note)
        bach = facts.load_facts("39669950000149")["facts"]["allocation"]
        self.assertEqual({s["page"] for s in bach["sources"]}, {38, 41, 106})
        self.assertIn("Teto de 100%", bach["display"])
        recarga = facts.load_facts("40919667000107")["facts"]["allocation"]
        self.assertIn("180 dias", recarga["display"])
        self.assertIn("67% a 100%", recarga["display"])

    def test_published_facts_are_approved_short_and_grounded(self):
        for path in facts.FACTS_DIR.glob("*.json"):
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(payload["validation"]["approved"], path.name)
            for row_id, fact in payload["facts"].items():
                self.assertLessEqual(len(fact["display"]), 90, (path.name, row_id))
                if fact.get("limit_conflict"):
                    self.assertIsNone(fact.get("value"), (path.name, row_id))
                if fact["status"] == "confirmed" and row_id != "fund_type":
                    self.assertTrue(fact["sources"], (path.name, row_id))
                    evidence = " ".join(s["excerpt"] for s in fact["sources"])
                    self.assertEqual(unsupported_numbers(fact["display"], evidence), [], (path.name, row_id))
                if fact["status"] in {"nd", "not_applicable", "absent"}:
                    self.assertTrue(fact["reason"], (path.name, row_id))



def test_margin_is_not_calculated_without_receivables_or_under_an_unfinished_grace_period():
    empty = facts.observe("allocation", _fact("≥ 50% do PL", 50), {"credit_rights": 0, "net_asset_value": 100.0, "pdd": 0}, "Consignado")
    assert empty.state == "sem carteira no informe" and empty.headroom is None
    values = {"subordinated_and_mezzanine_quotas": 20.0, "net_asset_value": 100.0}
    waiting = facts.observe("sub_senior", _fact("≥ 25% do PL; 15% na carência", 25), values, "Consignado")
    assert waiting.observed == 20.0 and waiting.headroom is None and "carência" in waiting.note
    assert facts.observe("sub_senior", _fact("≥ 25% do PL", 25), values, "Consignado").headroom == -5.0


def test_missing_minimum_is_said_only_when_the_approved_reading_says_so():
    with _Store() as store:
        store.fund("1" * 14, "Consignado", {"sub_senior": {"display": "", "status": "nd", "reason": "sem percentual no regulamento vigente", "sources": []}})
        store.fund("2" * 14, "Consignado", {"sub_senior": {"display": "", "status": "nd", "reason": "cláusula não localizada", "sources": []}})
        store._clear()
        assert facts.without_minimum("1" * 14) == "sem percentual no regulamento vigente"
        assert facts.without_minimum("2" * 14) == ""


if __name__ == "__main__":
    unittest.main()
