"""One mutually authenticated delivery of the provider route from HOME to LG1.

Only the LG1 relay receives the key. It stays out of SSH output, the laptop,
Android, request logs and stored routes. The nginx prefix is temporary.
"""
import hmac
import json
import socket
import ssl

from .rtmp import read
from .security import server_context, client_context, read_private
from .status import der, wireguard_route, STATUS_PORT

HEADER = b"STATION-TEST-ROUTE-1\n"
OK = b"STATION-TEST-RECEIVED\n"


def deliver(root, net, endpoint):
    local, peer = net["local"], net["peer"]
    wireguard_route(local, peer)
    ctx = client_context(root / "gateway.pem")
    ctx.load_cert_chain(root / "observer.pem", root / "observer.key")
    message = json.dumps({"endpoint": endpoint["url"], "key": endpoint["key"]}).encode()
    if not 1 <= len(message) <= 1024 or endpoint["name"] != "RTMP-Basic":
        raise ValueError("Invalid Basic destination")
    with socket.create_connection((peer, STATUS_PORT), 5, source_address=(local, 0)) as raw, \
            ctx.wrap_socket(raw, server_hostname=peer) as conn, conn.makefile("rb") as stream:
        if not hmac.compare_digest(conn.getpeercert(binary_form=True), der(root / "gateway.pem")):
            raise ValueError("Wrong LG1 peer")
        conn.sendall(HEADER + len(message).to_bytes(2) + message)
        if read(stream, len(OK)) != OK:
            raise ValueError("Transfer rejected")


def receive(root, net, validate, ready):
    local, peer = net["local"], net["peer"]
    wireguard_route(local, peer)
    ctx = server_context(root)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=read_private(root / "observer.pem").decode("ascii"))
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((local, STATUS_PORT))
        listener.settimeout(90)
        listener.listen(1)
        ready({"awaiting_home": True})
        client, remote = listener.accept()
        with client:
            if remote[0] != peer:
                raise ValueError("Unexpected peer")
            client.settimeout(4)
            with ctx.wrap_socket(client, server_side=True) as conn, conn.makefile("rb") as stream:
                if (not hmac.compare_digest(conn.getpeercert(binary_form=True), der(root / "observer.pem"))
                        or read(stream, len(HEADER)) != HEADER):
                    raise ValueError("Wrong test client")
                size = int.from_bytes(read(stream, 2), "big")
                if not 1 <= size <= 1024:
                    raise ValueError("Route too long")
                entry = json.loads(read(stream, size))
                if type(entry) is not dict or set(entry) != {"endpoint", "key"}:
                    raise ValueError("Wrong destination fields")
                approved = validate(entry)
                conn.sendall(OK)
                return approved
