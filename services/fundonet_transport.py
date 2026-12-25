"""Transporte HTTP do Fundos.NET: conexões reaproveitadas sob um limite único do processo."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
import http.client
from http.cookiejar import CookieJar
import io
import threading
import time
import urllib.error
import urllib.request


# Uma única sessão já fazia até 4 pedidos ao mesmo tempo; agora esse é o teto de todas juntas.
MAX_SIMULTANEOUS_REQUESTS = 4
# Os servidores costumam fechar conexões ociosas depois disso.
IDLE_CONNECTION_SECONDS = 20.0
# Além deste prazo a página não fica esperando: a busca falha e é repetida depois.
MAX_REQUESTED_WAIT_SECONDS = 30.0


class ProviderAskedToWaitError(OSError):
    """O provedor pediu uma pausa maior do que a página pode esperar."""


class FundosNetTransport:
    """Sessões, listagens e downloads dividem as mesmas vagas e conexões."""

    def __init__(self, max_requests: int = MAX_SIMULTANEOUS_REQUESTS) -> None:
        self.max_requests = max_requests
        self._slots = threading.BoundedSemaphore(max_requests)
        self._lock = threading.Lock()
        self._idle: list[tuple[tuple[str, str], http.client.HTTPConnection, float]] = []
        self._resume_at = 0.0

    def read(
        self,
        request: urllib.request.Request,
        *,
        opener: urllib.request.OpenerDirector,
        cookie_jar: CookieJar,
        timeout: float,
    ) -> bytes:
        with self._slot():
            if not _goes_through_proxy(request):
                body = self._read_reusing_connection(request, cookie_jar=cookie_jar, timeout=timeout)
                if body is not None:
                    return body
            with opener.open(request, timeout=timeout) as response:
                return response.read()

    def pause(self, seconds: float) -> None:
        """Suspende os próximos pedidos do processo inteiro, como pede um HTTP 429."""

        with self._lock:
            self._resume_at = max(self._resume_at, time.monotonic() + max(seconds, 0.0))

    @contextmanager
    def _slot(self) -> Iterator[None]:
        while True:
            remaining = self._resume_at - time.monotonic()
            if remaining > MAX_REQUESTED_WAIT_SECONDS:
                raise ProviderAskedToWaitError(f"o provedor pediu para aguardar {remaining:.0f} s")
            if remaining > 0:
                time.sleep(remaining)
            self._slots.acquire()
            if time.monotonic() >= self._resume_at:
                break
            self._slots.release()  # a pausa chegou enquanto este pedido esperava a vaga
        try:
            yield
        finally:
            self._slots.release()

    def _read_reusing_connection(
        self, request: urllib.request.Request, *, cookie_jar: CookieJar, timeout: float
    ) -> bytes | None:
        """Devolve o corpo, ou None quando cabe ao urllib seguir um redirecionamento."""

        key = (request.type, request.host)
        cookie_jar.add_cookie_header(request)
        connection, reused = self._take(key), True
        while True:
            if connection is None:
                factory = http.client.HTTPSConnection if key[0] == "https" else http.client.HTTPConnection
                connection, reused = factory(key[1], timeout=timeout), False
            try:
                connection.timeout = timeout
                if connection.sock is not None:
                    connection.sock.settimeout(timeout)
                connection.request("GET", request.selector, headers=dict(request.header_items()))
                response = connection.getresponse()
            except (ConnectionError, http.client.CannotSendRequest):
                connection.close()
                if not reused:
                    raise
                connection = None  # o servidor fechou a conexão ociosa: repete em uma nova
                continue
            except BaseException:
                connection.close()
                raise
            break
        try:
            body = response.read()
        except BaseException:
            connection.close()
            raise
        cookie_jar.extract_cookies(response, request)
        if response.will_close:
            connection.close()
        else:
            self._give_back(key, connection)
        if response.status in (301, 302, 303, 307, 308):
            return None
        if not 200 <= response.status < 300:
            raise urllib.error.HTTPError(
                request.full_url, response.status, response.reason, response.headers, io.BytesIO(body)
            )
        return body

    def _take(self, key: tuple[str, str]) -> http.client.HTTPConnection | None:
        with self._lock:
            now = time.monotonic()
            for item in [item for item in self._idle if now - item[2] > IDLE_CONNECTION_SECONDS]:
                self._idle.remove(item)
                item[1].close()
            for index in range(len(self._idle) - 1, -1, -1):
                if self._idle[index][0] == key:
                    return self._idle.pop(index)[1]
        return None

    def _give_back(self, key: tuple[str, str], connection: http.client.HTTPConnection) -> None:
        with self._lock:
            self._idle.append((key, connection, time.monotonic()))
            while len(self._idle) > self.max_requests:
                self._idle.pop(0)[1].close()


def _goes_through_proxy(request: urllib.request.Request) -> bool:
    """Com proxy configurado, o urllib continua cuidando do túnel, sem reaproveitar conexão."""

    return request.type in urllib.request.getproxies() and not urllib.request.proxy_bypass(request.host)


def requested_wait_seconds(headers) -> float | None:  # noqa: ANN001
    """Lê o Retry-After, que pode vir em segundos ou como data."""

    value = str((headers.get("Retry-After") if headers else "") or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(moment.timestamp() - time.time(), 0.0)


SHARED_TRANSPORT = FundosNetTransport()
