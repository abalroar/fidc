"""Um mês que não carregou nunca vira zero, aparece como falha e volta sozinho."""

from __future__ import annotations

import csv
from datetime import date
import http.client
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

import pandas as pd

from services import ime_loader
from services.fundonet_client import FundosNetClient
from services.fundonet_errors import NoDocumentsFoundError, ProviderUnavailableError
from services.fundonet_models import DocumentoFundo
from services.fundonet_service import InformeMensalService
from services.ime_loader import (
    FAILED_REFRESH_RETRY_SECONDS,
    MISSING_COMPETENCE_REFRESH_TTL_SECONDS,
    informe_source_is_current,
    informe_source_record,
    load_or_extract_informe,
    missing_competence_refresh_reason,
    repair_cached_informes,
)

CNPJ = "12345678000199"
MONTHS = ("01/2026", "02/2026", "03/2026")
PERIOD = {"cnpj_fundo": CNPJ, "data_inicial": date(2026, 1, 1), "data_final": date(2026, 3, 1)}


class _FakeClient:
    """Fundos.NET de mentira: publica ``months`` e falha nos documentos de ``broken``."""

    def __init__(self, months=MONTHS, broken=()) -> None:  # noqa: ANN001
        self.months = list(months)
        self.broken = set(broken)
        self.offline = False
        self.values = {month: 100 + index for index, month in enumerate(MONTHS)}
        self.requests = 0

    def listar_documentos_ime(self, cnpj, *, fast_fail=False):  # noqa: ANN001
        self.requests += 1
        if self.offline:
            raise ProviderUnavailableError("fora do ar")
        return [
            DocumentoFundo(
                id=index + 1, categoria="Informes Periódicos", tipo="Informe Mensal Estruturado", especie="",
                data_referencia=month, data_entrega="10/04/2026 09:00", nome_fundo="FIDC Teste", nome_arquivo=None,
                versao=1, status="AC", fundo_ou_classe="Fundo", raw={},
            )
            for index, month in enumerate(MONTHS)
            if month in self.months
        ]

    def download_documento(self, doc_id):  # noqa: ANN001
        self.requests += 1
        month = MONTHS[doc_id - 1]
        if month in self.broken:
            raise ProviderUnavailableError("conexão derrubada")
        return (
            f'<?xml version="1.0"?><DOC_ARQ><CAB_INFORM><DT_COMPT>{month}</DT_COMPT></CAB_INFORM><LISTA_INFORM>'
            f"<PATRLIQ><VL_PATRIM_LIQ>{self.values[month]},00</VL_PATRIM_LIQ></PATRLIQ></LISTA_INFORM></DOC_ARQ>"
        ).encode()


class _CacheCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = _FakeClient()

    def load(self, *, force: bool = False):  # noqa: ANN201
        return load_or_extract_informe(
            **PERIOD, service=InformeMensalService(self.client), cache_root=self.root,
            portable_cache_root=self.root / "sem-pacotes", force_refresh=force,
        )

    @staticmethod
    def reason(cached, *, after: float = 0.0) -> str:  # noqa: ANN001
        missing = [month for month in MONTHS if month not in cached.result.competencias]
        return missing_competence_refresh_reason(
            cached, missing_competences=missing, now_timestamp=time.time() + after
        )

    @staticmethod
    def header(cached) -> list[str]:  # noqa: ANN001
        with cached.result.wide_csv_path.open(encoding="utf-8", newline="") as fp:
            return next(csv.reader(fp))

    def poison(self) -> tuple[Path, bytes]:
        """Reproduz o cache das versões anteriores: mês com falha listado e coluna vazia."""

        self.client.broken = {"03/2026"}
        cached = self.load()
        expected = cached.result.wide_csv_path.read_bytes()
        rows = list(csv.reader(io.StringIO(expected.decode(), newline="")))
        with cached.result.wide_csv_path.open("w", encoding="utf-8", newline="") as fp:
            csv.writer(fp).writerows(
                row[:5] + (["03/2026"] if index == 0 else [""]) + row[5:] for index, row in enumerate(rows)
            )
        manifest_path = cached.cache_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["competencias"] = ["03/2026", *manifest["competencias"]]
        del manifest["failed_competencias"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        (cached.cache_dir / ime_loader.REFRESH_STATE_FILENAME).unlink()
        return cached.cache_dir, expected


class FailedMonthTests(_CacheCase):
    def test_failed_month_is_missing_instead_of_an_empty_column(self) -> None:
        self.client.broken = {"03/2026"}
        cached = self.load()

        self.assertEqual(["02/2026", "01/2026"], cached.result.competencias)
        self.assertNotIn("03/2026", self.header(cached))
        self.assertEqual(["03/2026"], ime_loader.failed_document_competences(cached.result.docs_df))

    def test_retry_waits_grows_and_clears_when_the_month_loads(self) -> None:
        self.client.broken = {"03/2026"}
        self.load()
        for wait in FAILED_REFRESH_RETRY_SECONDS[:3]:
            cached = self.load()
            self.assertEqual("", self.reason(cached, after=wait - 5))
            self.assertEqual("cache_requested_competencies_failed_to_load", self.reason(cached, after=wait + 5))
            self.load(force=True)

        self.client.broken = set()
        self.load(force=True)
        healed = self.load()
        self.assertEqual(["03/2026", "02/2026", "01/2026"], healed.result.competencias)
        self.assertEqual(0.0, healed.refresh_retry_at)
        self.assertFalse((healed.cache_dir / ime_loader.REFRESH_STATE_FILENAME).exists())

    def test_retry_wait_is_capped_at_one_search_per_day(self) -> None:
        for _ in range(12):
            ime_loader._register_failed_refresh(self.root / "x", source_unverified=False)
        wait = ime_loader._refresh_state_fields(self.root / "x")["refresh_retry_at"] - time.time()
        self.assertAlmostEqual(FAILED_REFRESH_RETRY_SECONDS[-1], wait, delta=5)

    def test_failed_refresh_keeps_the_cache_and_waits(self) -> None:
        self.client.months = ["01/2026", "02/2026"]
        self.load()
        self.client.offline = True
        with self.assertRaises(ProviderUnavailableError):
            self.load(force=True)

        cached = self.load()
        self.assertEqual(["02/2026", "01/2026"], cached.result.competencias)
        self.assertTrue(cached.source_unverified)
        self.assertEqual("", self.reason(cached))
        self.assertEqual("cache_previous_source_refresh_failed", self.reason(cached, after=65))

    def test_refresh_that_loses_a_loaded_month_does_not_replace_the_cache(self) -> None:
        self.client.months = ["01/2026", "02/2026"]
        self.load()
        self.client.months, self.client.broken = list(MONTHS), {"01/2026"}
        kept = self.load(force=True)

        self.assertEqual(["02/2026", "01/2026"], kept.result.competencias)
        self.assertTrue(kept.source_unverified)
        self.client.broken = set()
        self.assertEqual(["03/2026", "02/2026", "01/2026"], self.load(force=True).result.competencias)

    def test_month_unreadable_at_the_source_does_not_hold_back_new_months_forever(self) -> None:
        self.client.months = ["01/2026", "02/2026"]
        self.load()
        self.client.months, self.client.broken = list(MONTHS), {"01/2026"}
        for _ in range(ime_loader.KEEP_CACHE_FAILED_REFRESHES):
            self.assertNotIn("03/2026", self.load(force=True).result.competencias)
        accepted = self.load(force=True)

        self.assertEqual(["03/2026", "02/2026"], accepted.result.competencias)
        self.assertEqual(["01/2026"], ime_loader.failed_document_competences(accepted.result.docs_df))

    def test_source_without_documents_waits_but_is_not_a_source_failure(self) -> None:
        self.client.months = ["01/2026"]
        self.load()
        self.client.months = []
        with self.assertRaises(NoDocumentsFoundError):
            self.load(force=True)
        cached = self.load()
        self.assertFalse(cached.source_unverified)
        self.assertEqual("", self.reason(cached))

    def test_every_document_failing_on_the_network_is_a_provider_failure(self) -> None:
        self.client.broken = set(MONTHS)
        with self.assertRaises(ProviderUnavailableError):
            self.load()


    def test_temporary_files_are_removed_after_the_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir, patch.object(tempfile, "tempdir", tmp_dir):
            self.load()
            self.assertEqual([], list(Path(tmp_dir).iterdir()))


class PoisonedCacheTests(_CacheCase):
    def test_old_cache_with_empty_month_is_repaired_and_searched_again(self) -> None:
        _, expected = self.poison()
        cached = self.load()

        self.assertEqual(["02/2026", "01/2026"], cached.result.competencias)
        self.assertEqual(expected, cached.result.wide_csv_path.read_bytes())
        self.assertEqual("cache_requested_competencies_failed_to_load", self.reason(cached))
        sheet = pd.read_excel(cached.result.excel_path, sheet_name="informes_campos")
        self.assertNotIn("03/2026", sheet.columns)

    def test_sweep_repairs_for_readers_of_the_manifest_and_marks_checked_caches(self) -> None:
        cache_dir, _ = self.poison()
        self.assertEqual(1, repair_cached_informes(self.root))
        manifest_path = cache_dir / "manifest.json"
        self.assertEqual(["02/2026", "01/2026"], json.loads(manifest_path.read_text())["competencias"])
        self.assertEqual(0, repair_cached_informes(self.root))

    def test_sweep_keeps_the_age_of_a_healthy_cache(self) -> None:
        cached = self.load()
        manifest_path = cached.cache_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["failed_competencias"]
        manifest_path.write_text(json.dumps(manifest))
        os.utime(manifest_path, (1_700_000_000, 1_700_000_000))

        self.assertEqual(0, repair_cached_informes(self.root))
        self.assertEqual(1_700_000_000, manifest_path.stat().st_mtime)
        self.assertEqual([], json.loads(manifest_path.read_text())["failed_competencias"])


class DerivedOutputFreshnessTests(_CacheCase):
    def current(self, source, *, after: float = 0.0) -> bool:  # noqa: ANN001
        return informe_source_is_current(source, **PERIOD, now_timestamp=time.time() + after)

    def test_complete_period_stays_current_until_the_informe_is_rewritten(self) -> None:
        source = json.loads(json.dumps(informe_source_record(self.load())))
        self.assertTrue(self.current(source, after=365 * 24 * 3600))

        self.client.values["03/2026"] = 999
        self.load(force=True)
        self.assertFalse(self.current(source))

    def test_unpublished_month_is_searched_again_after_a_day(self) -> None:
        self.client.months = ["01/2026", "02/2026"]
        source = informe_source_record(self.load())
        self.assertTrue(self.current(source, after=MISSING_COMPETENCE_REFRESH_TTL_SECONDS - 60))
        self.assertFalse(self.current(source, after=MISSING_COMPETENCE_REFRESH_TTL_SECONDS + 60))

    def test_failed_month_expires_with_the_retry_wait(self) -> None:
        self.client.broken = {"01/2026"}
        source = informe_source_record(self.load())
        self.assertTrue(self.current(source))
        self.assertFalse(self.current(source, after=FAILED_REFRESH_RETRY_SECONDS[0] + 5))

    def test_months_before_the_first_informe_do_not_expire_the_outputs(self) -> None:
        self.client.months = ["02/2026", "03/2026"]
        source = informe_source_record(self.load())
        self.assertTrue(self.current(source, after=365 * 24 * 3600))

    def test_missing_files_are_not_current(self) -> None:
        cached = self.load()
        source = informe_source_record(cached)
        cached.result.listas_csv_path.unlink()
        self.assertFalse(self.current(source))


class ConcurrentSessionsTests(_CacheCase):
    def test_a_failed_download_never_overwrites_the_complete_one(self) -> None:
        good, bad = _FakeClient(), _FakeClient(broken={"03/2026"})

        def run(client) -> None:  # noqa: ANN001
            for _ in range(6):
                load_or_extract_informe(
                    **PERIOD, service=InformeMensalService(client), cache_root=self.root,
                    portable_cache_root=self.root / "sem-pacotes", force_refresh=True,
                )

        self.load()
        errors: list[BaseException] = []
        stop = threading.Event()

        def read() -> None:
            try:
                while not stop.is_set():
                    cached = self.load()
                    assert "03/2026" in cached.result.competencias
                    assert "03/2026" in self.header(cached)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        reader = threading.Thread(target=read)
        writers = [threading.Thread(target=run, args=(client,)) for client in (good, bad)]
        reader.start()
        for thread in writers:
            thread.start()
        for thread in writers:
            thread.join()
        stop.set()
        reader.join()

        self.assertEqual([], errors)
        self.assertEqual([], [path.name for path in self.root.rglob("*.tmp")])


class ClientRetryTests(unittest.TestCase):
    def get(self, *outcomes):  # noqa: ANN002, ANN201
        pending = list(outcomes)

        def open_(request, timeout):  # noqa: ANN001, ANN202
            outcome = pending.pop(0)
            if isinstance(outcome, tuple):  # falha durante a leitura do corpo
                class Body(io.BytesIO):
                    def read(self, *args):  # noqa: ANN002, ANN202
                        raise outcome[0]
                return Body()
            if isinstance(outcome, Exception):
                raise outcome
            return io.BytesIO(outcome)

        client = FundosNetClient()
        client.transport = SimpleNamespace(read=lambda request, **kwargs: open_(request, kwargs["timeout"]).read())
        with patch("services.fundonet_client.time.sleep"):
            return client.download_documento(1)

    def test_body_cut_or_connection_dropped_is_retried(self) -> None:
        body = b"<?xml version='1.0'?><DOC_ARQ/>"
        for failure in (
            (http.client.IncompleteRead(b"<?xml"),),
            (ConnectionResetError(),),
            http.client.RemoteDisconnected("fechou"),
            ConnectionResetError(),
        ):
            with self.subTest(failure=failure):
                self.assertEqual(body, self.get(failure, body))

    def test_persistent_drop_becomes_a_provider_error(self) -> None:
        cut = (http.client.IncompleteRead(b""),)
        with self.assertRaises(ProviderUnavailableError):
            self.get(cut, cut, cut)

    def test_error_response_with_cut_body_keeps_the_http_status(self) -> None:
        class Cut(io.BytesIO):
            def read(self, *args):  # noqa: ANN002, ANN202
                raise http.client.IncompleteRead(b"")

        error = urllib.error.HTTPError("http://x", 404, "nada", {}, Cut())
        with self.assertRaises(ProviderUnavailableError) as raised:
            self.get(error)
        self.assertEqual(404, raised.exception.details["http_status"])


if __name__ == "__main__":
    unittest.main()
