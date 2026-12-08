"""SSH-туннель к базе: локальный порт -> SSH -> хост:порт базы (как его видно с сервера).

Драйверу базы (pymysql, psycopg) не нужно ничего знать про SSH — он подключается к
127.0.0.1:<наш порт>, а мы каждое входящее соединение пробрасываем через уже открытое
SSH-соединение каналом direct-tcpip (то же, что делает `ssh -L`).

Слушаем ТОЛЬКО 127.0.0.1 и случайный свободный порт: снаружи машины туннель не виден.
"""
import select
import socket
import threading


class Tunnel:
    def __init__(self, transport, remote_host: str, remote_port: int):
        self.transport, self.remote = transport, (remote_host, int(remote_port))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.closed = False
        self.last_error: str | None = None
        self._pairs: set = set()
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True, name=f"tunnel {self.port}").start()

    @property
    def alive(self) -> bool:
        return not self.closed and bool(getattr(self.transport, "is_active", lambda: True)())

    def _accept(self):
        while not self.closed:
            try:
                client, addr = self.sock.accept()
            except OSError:
                break                              # сокет закрыли — выходим
            try:
                chan = self.transport.open_channel("direct-tcpip", self.remote, addr)
            except Exception as e:                 # сервер не пустил / база недоступна с сервера
                self.last_error = f"{type(e).__name__}: {e}"
                client.close()
                continue
            if chan is None:
                self.last_error = "SSH-сервер отказал в пробросе порта"
                client.close()
                continue
            with self._lock:
                self._pairs.add((client, chan))
            threading.Thread(target=self._pump, args=(client, chan), daemon=True).start()

    def _pump(self, a, b):
        try:
            while not self.closed:
                r, _, _ = select.select([a, b], [], [], 1.0)
                for src in r:
                    data = src.recv(65536)
                    if not data:
                        return
                    (b if src is a else a).sendall(data)
        except OSError:
            pass
        finally:
            for x in (a, b):
                try:
                    x.close()
                except Exception:
                    pass
            with self._lock:
                self._pairs.discard((a, b))

    def close(self):
        self.closed = True
        # Просто close() из другого потока НЕ прерывает висящий accept() в Linux —
        # ядро продолжило бы принимать соединения на «закрытый» туннель. shutdown() его будит.
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        with self._lock:
            pairs = list(self._pairs)
        for a, b in pairs:
            for x in (a, b):
                try:
                    x.close()
                except Exception:
                    pass
