import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import documentary_facts_tool as tool
from services import documentary_facts_sources as sources
from services.documentary_facts_sources import Document, fold
from services.documentary_facts_update import Tokens, new_runs, relocate
from services.documentary_facts_validation import unsupported_numbers

CNPJ = "11111111000111"
CLAUSE = ("5.1 Pela prestação dos serviços de administração fiduciária do Fundo, a Classe pagará à Alfa Distribuidora "
          "a taxa equivalente a 0,11% ao ano incidente sobre o patrimônio líquido, calculada e provisionada todo dia útil")


def _found(old, new, answer=""):
    passage = relocate(fold(old), 1, Tokens.of(fold(new)), lambda position: 1, Tokens.of(fold(old)))
    return passage, passage and passage.wording_only(fold(answer))


class RelocateTests(unittest.TestCase):
    def test_moved_passage_is_the_same(self):
        passage, _ = _found(CLAUSE, "Capítulo novo com outras regras para os cotistas da classe. " + CLAUSE + " e paga no mês seguinte.")
        self.assertTrue(passage.same)

    def test_figure_or_negation_is_never_wording_only(self):
        for new in (CLAUSE.replace("0,11%", "0,15%"), CLAUSE.replace("pagará", "não pagará")):
            passage, wording = _found(CLAUSE, new)
            self.assertFalse(passage.same)
            self.assertFalse(wording)

    def test_company_in_the_answer_is_never_wording_only(self):
        new = CLAUSE.replace("Alfa Distribuidora", "Beta Distribuidora")
        self.assertTrue(_found(CLAUSE, new)[1])
        self.assertFalse(_found(CLAUSE, new, "Alfa Distribuidora")[1])

    def test_page_number_and_signature_stamp_are_ignored(self):
        cut = CLAUSE.index("a taxa equivalente")
        stamp = " 1 Docusign Envelope ID: 00203DFA-A462-8621-8268-845A3B1BE673 "
        passage, _ = _found(CLAUSE, CLAUSE[:cut] + stamp + CLAUSE[cut:])
        self.assertTrue(passage.same)

    def test_removed_passage_is_not_found(self):
        self.assertIsNone(_found(CLAUSE, "O regulamento passou a tratar somente da política de investimento e dos critérios de elegibilidade.")[0])

    def test_added_rule_is_listed(self):
        added = "A gestora deverá manter reserva de liquidez equivalente a três meses de despesas ordinárias"
        text = fold(CLAUSE + ". " + added)
        runs = new_runs(Tokens.of(fold(CLAUSE)), Tokens.of(text), lambda position: 1)
        self.assertEqual(len(runs), 1)
        self.assertIn("reserva de liquidez", text[slice(*runs[0])])


class _Corpus:
    """Temporary corpus and published facts of one fund."""

    def __init__(self, test, *docs):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.docs = []
        for doc_id, kind, delivered, pages, text in docs:
            path = self.root / f"{doc_id}.txt"
            path.write_text(text, encoding="utf-8")
            self.docs.append(Document(str(doc_id), kind, "", "", delivered, "", str(path), pages))
        for module in (sources, tool):
            self._patch(test, module, "documents", lambda cnpj: list(self.docs))
        self._patch(test, sources, "DILIGENCE", self.root)
        self._patch(test, tool, "FACTS_DIR", self.root)

    @staticmethod
    def _patch(test, module, name, value):
        item = patch.object(module, name, value)
        item.start()
        test.addCleanup(item.stop)

    def publish(self, facts, documents):
        payload = {"cnpj": CNPJ, "name": "FUNDO ALFA", "fund_type": "Crédito pessoal", "leitura": "Leitura", "facts": facts, "documents": documents}
        (self.root / f"{CNPJ}.json").write_text(json.dumps(payload), encoding="utf-8")


class CurrentDocumentsTests(unittest.TestCase):
    def test_act_and_full_text_filed_on_the_same_day_are_both_read(self):
        _Corpus(self, (10, "regulamento", "01/02/2025", 90, "antigo"), (21, "regulamento", "11/12/2026", 100, "completo"),
                (22, "regulamento", "11/12/2026", 2, "ata"))
        self.assertEqual([d.id for d in sources.current_documents(CNPJ)[0]], ["21", "22"])

    def test_full_text_filed_last_is_enough(self):
        _Corpus(self, (22, "regulamento", "10/12/2026", 2, "ata"), (23, "regulamento", "11/12/2026", 100, "completo"))
        self.assertEqual([d.id for d in sources.current_documents(CNPJ)[0]], ["23"])


class BuildUpdateTests(unittest.TestCase):
    def test_update_keeps_issuance_marks_changes_and_makes_the_act_citable(self):
        issue = "As cotas seniores da primeira série terão remuneração equivalente à taxa DI acrescida de 3,50% ao ano até o resgate"
        manager = "A gestão da carteira da classe será exercida pela Gama Gestora de Recursos, com sede na cidade de São Paulo e registro na CVM"
        corpus = _Corpus(self, (10, "regulamento", "01/02/2025", 90, f"{CLAUSE}. {manager}."),
                         (21, "regulamento", "11/12/2026", 100, f"{CLAUSE.replace('0,11%', '0,15%')}. {manager}."),
                         (22, "regulamento", "11/12/2026", 2, "Ata da assembleia que aprovou a alteração da taxa de administração."))

        def fact(display, doc, kind, text):
            return {"display": display, "status": "confirmed",
                    "sources": [{"document_id": doc, "kind": kind, "date": "01/02/2025", "page": 1, "excerpt": text}]}

        corpus.publish({"admin_fee": fact("0,11% a.a. do PL", "10", "Regulamento", CLAUSE),
                        "manager": fact("Gama Gestora", "10", "Regulamento", manager),
                        "target_senior": fact("DI + 3,50% a.a.", "5", "Instrumento de emissão", issue)},
                       {"D1": {"document_id": "10", "kind": "Regulamento", "title": "Regulamento"},
                        "D2": {"document_id": "5", "kind": "Instrumento de emissão", "title": "Suplemento"}})
        work = corpus.root / "work"
        work.mkdir()
        report, answers = tool.build_update(CNPJ, work)
        lines = answers.splitlines()
        self.assertIn("admin_fee:", lines)
        self.assertTrue(any(line.startswith("# admin_fee: 0,11%") for line in lines))
        self.assertTrue(any(line.startswith("manager: Gama Gestora | u") for line in lines))
        self.assertTrue(any(line.startswith("target_senior: DI + 3,50% a.a. | u") for line in lines))
        self.assertIn("agora «0,15»", report)
        self.assertIn("Ato curto, leia inteiro", report)
        self.assertIn("22", json.loads((work / f"{CNPJ}.json").read_text())["labels"])

    def test_minutes_that_carry_the_whole_regulation_are_replaced(self):
        for pages, kept in ((167, False), (3, True)):
            with self.subTest(pages=pages):
                corpus = _Corpus(self, (10, "assembleia", "07/11/2025", pages, f"{CLAUSE}."),
                                 (21, "regulamento", "17/11/2026", 187, f"{CLAUSE.replace('0,11%', '0,15%')}."))
                source = {"document_id": "10", "kind": "Ata", "date": "07/11/2025", "page": 1, "excerpt": CLAUSE}
                corpus.publish({"admin_fee": {"display": "0,11% a.a. do PL", "status": "confirmed", "sources": [source]}},
                               {"D1": {"document_id": "10", "kind": "Ata", "title": "AGE"}})
                work = corpus.root / "work"
                work.mkdir()
                lines = tool.build_update(CNPJ, work)[1].splitlines()
                self.assertEqual(any(line.startswith("admin_fee: 0,11%") for line in lines), kept)


class NumberTests(unittest.TestCase):
    def test_space_left_by_the_pdf_inside_a_decimal(self):
        self.assertEqual(unsupported_numbers("0,05% a.a.", "taxa de 0, 05 % ao ano"), [])
        self.assertTrue(unsupported_numbers("0,06% a.a.", "taxa de 0, 05 % ao ano"))

    def test_number_glued_to_the_comma_before_it(self):
        self.assertEqual(unsupported_numbers("1% do PL", "a, no mínimo,1% (um por cento)"), [])
        self.assertTrue(unsupported_numbers("5% do PL", "taxa de 0,5% ao ano"))


if __name__ == "__main__":
    unittest.main()
