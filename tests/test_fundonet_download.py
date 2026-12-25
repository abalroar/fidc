"""Downloads do Fundos.NET: limite único, conexões reaproveitadas e cache por documento."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from services import fundonet_transport
from services.fundonet_client import FundosNetClient
from services.fundonet_document_cache import InformeDocumentCache
from services.fundonet_errors import ProviderUnavailableError
from services.fundonet_service import InformeMensalService
from services.fundonet_transport import FundosNetTransport, requested_wait_seconds

CNPJ = "12345678000199"
MONTHS = [f"{month:02d}/2026" for month in range(1, 9)]


def _informe(month: str, value: object = 1) -> bytes:
    return (
        f'<?xml version="1.0"?><DOC_ARQ><CAB_INFORM><DT_COMPT>{month}</DT_COMPT></CAB_INFORM><LISTA_INFORM>'
        f"<PATRLIQ><VL_PATRIM_LIQ>{value},00</VL_PATRIM_LIQ></PATRLIQ></LISTA_INFORM></DOC_ARQ>"
    ).encode()


class _Provider:
    """Servidor HTTP local com o contrato do Fundos.NET."""

    def __init__(self) -> None:
        self.docs = {index + 1: (month, 1, index + 1) for index, month in enumerate(MONTHS)}
        self.replies: list[tuple[int, dict[str, str]]] = []  # respostas de erro, uma por pedido
        self.downloads: list[int] = []
        self.cookies: list[str | None] = []
        self.connections = self.running = self.most_running = 0
        self.close_after_reply = False
        self.first_is_slow = False
        lock = threading.Lock()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def setup(self) -> None:
                super().setup()
                with lock:
                    provider.connections += 1

            def log_message(self, *args) -> None:  # noqa: ANN002
                return

            def reply(self, status: int, body: bytes, headers: dict[str, str]) -> None:
                self.send_response(status)
                for name, value in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)
                if provider.close_after_reply:  # fecha sem avisar, como faz um servidor ocioso
                    self.close_connection = True

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                query = parse_qs(url.query)
                with lock:
                    provider.running += 1
                    provider.most_running = max(provider.most_running, provider.running)
                    provider.cookies.append(self.headers.get("Cookie"))
                    failure = provider.replies.pop(0) if provider.replies else None
                try:
                    if failure:
                        self.reply(failure[0], b"", failure[1])
                    elif url.path.endswith("Dados"):
                        time.sleep(0.03)
                        rows = [
                            {
                                "id": doc_id, "tipoDocumento": "Informe Mensal Estruturado", "dataReferencia": month,
                                "dataEntrega": f"{version + 9}/09/2026 10:00", "versao": version, "status": "AC",
                            }
                            for doc_id, (month, version, _) in provider.docs.items()
                        ]
                        body = json.dumps({"recordsFiltered": len(rows), "data": rows}).encode()
                        self.reply(200, body, {"Set-Cookie": "JSESSIONID=abc; path=/"})
                    else:
                        doc_id = int(query["id"][0])
                        with lock:
                            provider.downloads.append(doc_id)
                        time.sleep(0.2 if provider.first_is_slow and doc_id == 1 else 0.03)
                        month, _, value = provider.docs[doc_id]
                        self.reply(200, _informe(month, value), {})
                finally:
                    with lock:
                        provider.running -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/fnet/publico"


class _ProviderCase(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = _Provider()
        self.addCleanup(self.provider.server.server_close)
        self.addCleanup(self.provider.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.transport = FundosNetTransport()
        base_url = patch("services.fundonet_client.BASE_URL", self.provider.url)
        base_url.start()
        self.addCleanup(base_url.stop)

    def client(self) -> FundosNetClient:
        return FundosNetClient(transport=self.transport)

    def run_service(self, *, months: int = len(MONTHS), cache: InformeDocumentCache | None = None):  # noqa: ANN201
        service = InformeMensalService(self.client(), document_cache=cache)
        return service.run(CNPJ, date(2026, 1, 1), date(2026, months, 1))


class TransportTests(_ProviderCase):
    def test_all_clients_share_one_limit_that_includes_listings(self) -> None:
        with ThreadPoolExecutor(16) as pool:
            futures = [pool.submit(self.client().download_documento, 1 + index % 8) for index in range(16)]
            futures += [pool.submit(self.client().listar_documentos_ime, CNPJ) for _ in range(8)]
            for future in futures:
                future.result()

        self.assertLessEqual(self.provider.most_running, 4)
        self.assertGreater(self.provider.most_running, 1)
        self.assertLessEqual(self.provider.connections, 5)

    def test_default_clients_use_the_process_transport(self) -> None:
        self.assertIs(FundosNetClient().transport, FundosNetClient().transport)
        self.assertEqual(4, FundosNetClient().transport.max_requests)

    def test_connection_closed_while_idle_is_replaced_without_using_a_retry(self) -> None:
        self.provider.close_after_reply = True
        client = self.client()
        with patch.object(client, "_retry_sleep_seconds", side_effect=AssertionError("não deveria repetir")):
            for doc_id in (1, 2, 3):
                client.download_documento(doc_id)
        self.assertEqual(3, self.provider.connections)

    def test_session_cookie_from_the_listing_follows_the_downloads(self) -> None:
        client = self.client()
        client.listar_documentos_ime(CNPJ)
        client.download_documento(1)
        self.assertEqual([None, "JSESSIONID=abc"], self.provider.cookies)

    def test_retry_after_pauses_every_request_of_the_process(self) -> None:
        self.provider.replies = [(429, {"Retry-After": "1"})]
        started = time.monotonic()
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.client().download_documento, 1)
            time.sleep(0.1)
            second = pool.submit(self.client().download_documento, 2)
            first.result(), second.result()
        self.assertGreaterEqual(time.monotonic() - started, 1.0)
        self.assertEqual({1, 2}, set(self.provider.downloads))

    def test_long_requested_wait_fails_instead_of_insisting(self) -> None:
        self.provider.replies = [(503, {"Retry-After": "3600"})]
        for _ in range(2):
            with self.assertRaisesRegex(ProviderUnavailableError, "aguardar"):
                self.client().download_documento(1)
        self.assertEqual([], self.provider.downloads)
        self.assertEqual(1, len(self.provider.cookies))

    def test_retry_after_accepts_seconds_and_dates(self) -> None:
        self.assertEqual(7.0, requested_wait_seconds({"Retry-After": "7"}))
        with patch.object(fundonet_transport.time, "time", return_value=1_792_584_000.0):
            self.assertEqual(30.0, requested_wait_seconds({"Retry-After": "Wed, 21 Oct 2026 12:00:30 GMT"}))
        self.assertIsNone(requested_wait_seconds({"Retry-After": "logo"}))
        self.assertIsNone(requested_wait_seconds({}))


class DocumentCacheTests(_ProviderCase):
    def test_parallel_downloads_keep_the_order_of_a_sequential_run(self) -> None:
        self.provider.first_is_slow = True
        parallel = self.run_service()
        self.transport = FundosNetTransport(max_requests=1)
        sequential = self.run_service()

        self.assertEqual(MONTHS, parallel.docs_df["competencia"].tolist())
        for name in ("docs_csv_path", "contas_csv_path", "listas_csv_path", "wide_csv_path"):
            self.assertEqual(getattr(sequential, name).read_bytes(), getattr(parallel, name).read_bytes(), name)

    def test_longer_period_downloads_only_the_new_months_and_a_rectified_one(self) -> None:
        cache = InformeDocumentCache(self.root)
        self.run_service(months=5, cache=cache)
        self.provider.downloads.clear()
        self.provider.docs[99] = (MONTHS[2], 2, 777)
        cached = self.run_service(cache=cache)

        self.assertEqual({6, 7, 8, 99}, set(self.provider.downloads))
        self.assertEqual(self.run_service().wide_csv_path.read_bytes(), cached.wide_csv_path.read_bytes())
        self.assertIn("777", cached.wide_csv_path.read_text(encoding="utf-8"))

    def test_page_stopped_midway_leaves_no_download_running_and_no_slot_taken(self) -> None:
        class Stopped(BaseException):
            """Como o StopException e o RerunException do Streamlit."""

        def stop(current, total, message) -> None:  # noqa: ANN001
            if current >= 1:
                raise Stopped

        service = InformeMensalService(self.client())
        with self.assertRaises(Stopped):
            service.run(CNPJ, date(2026, 1, 1), date(2026, 8, 1), progress_callback=stop)
        time.sleep(0.2)
        started = len(self.provider.downloads)
        time.sleep(0.3)

        self.assertEqual((started, 0), (len(self.provider.downloads), self.provider.running))
        self.assertLess(started, len(MONTHS))
        for _ in range(self.transport.max_requests):
            self.assertTrue(self.transport._slots.acquire(blocking=False))

    def test_two_sessions_share_the_same_download(self) -> None:
        cache = InformeDocumentCache(self.root)
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(self.run_service, cache=cache) for _ in range(2)]
            first, second = (item.result().wide_csv_path.read_bytes() for item in results)
        self.assertEqual(first, second)
        self.assertEqual(list(range(1, 9)), sorted(self.provider.downloads))

    def test_only_an_intact_informe_is_kept(self) -> None:
        cache = InformeDocumentCache(self.root)
        for body in (_informe("01/2026")[:-9], b"<?xml version='1.0'?><html/>"):
            self.assertEqual(body, cache.load(1, download=lambda _, body=body: body))
        self.assertEqual([], list(self.root.iterdir()))

    def test_corrupted_entry_and_failed_download_are_fetched_again(self) -> None:
        cache = InformeDocumentCache(self.root)
        with self.assertRaises(OSError):
            cache.load(1, download=lambda _: (_ for _ in ()).throw(OSError("queda")))
        good = _informe("01/2026")
        cache.load(1, download=lambda _: good)
        path = next(self.root.iterdir())
        path.write_bytes(path.read_bytes()[:-6])
        self.assertEqual(good, cache.load(1, download=lambda _: good))

    def test_cache_is_bounded_and_drops_the_least_used(self) -> None:
        cache = InformeDocumentCache(self.root, max_documents=10)
        for doc_id in range(1, 31):
            cache.load(doc_id, download=lambda _: _informe("01/2026"))
            cache.load(1, download=lambda _: self.fail("o mais usado saiu do cache"))
        self.assertLessEqual(len(list(self.root.iterdir())), 10)

    def test_injected_client_does_not_touch_the_shared_cache(self) -> None:
        self.assertIsNone(InformeMensalService(self.client()).document_cache)
        self.assertIs(InformeMensalService().document_cache, InformeMensalService().document_cache)


if __name__ == "__main__":
    unittest.main()
