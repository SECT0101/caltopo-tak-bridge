"""The twenty-seventh review: a time-out showed as a bare "TimeoutError: ", and some computer names stopped the
setup page from starting."""
import asyncio
import socket

from aiohttp import web
from cryptography import x509
from cryptography.x509.oid import NameOID

from caltopo_tak_bridge.caltopo import CalTopoClient, CalTopoError
from caltopo_tak_setup import certs


def test_a_caltopo_time_out_says_so_in_words(tmp_path):
    """Before: the Status screen and the log said "couldn't write an item from TAK: TimeoutError: "."""
    async def slow(request):
        await asyncio.sleep(5)
        return web.json_response({"status": "ok", "result": {}})

    async def go():
        app = web.Application()
        app.router.add_get("/api/v1/map/{m}/since/{t}", slow)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        c = CalTopoClient(f"http://127.0.0.1:{port}", timeout=0.5)
        try:
            await c.since("MAP1", 0)
        except CalTopoError as e:
            return str(e)
        finally:
            await c.close()
            await runner.cleanup()
        return "no error"

    text = asyncio.run(go())
    assert text == "no answer from CalTopo within 0.5 seconds"


def test_a_computer_name_with_letters_outside_a_to_z_doesnt_stop_the_page(tmp_path, monkeypatch):
    """Before: a name such as "Büro-PC" made the page's own certificate fail, and the page didn't start."""
    monkeypatch.setattr(socket, "gethostname", lambda: "Büro-PC")
    monkeypatch.setattr(socket, "getfqdn", lambda name="": "Büro-PC")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    cert_p, key_p = certs.page_certificate(tmp_path)
    cert = x509.load_pem_x509_certificate(cert_p.read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    assert key_p.exists()


def test_a_long_computer_name_doesnt_stop_the_page(tmp_path, monkeypatch):
    """Before: a computer name over 37 characters made the certificate's name too long, and the page didn't start."""
    long_name = "search-and-rescue-operations-center-laptop-02"
    monkeypatch.setattr(socket, "gethostname", lambda: long_name)
    monkeypatch.setattr(socket, "getfqdn", lambda name="": long_name)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    cert_p, _ = certs.page_certificate(tmp_path)
    cert = x509.load_pem_x509_certificate(cert_p.read_bytes())
    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    assert len(cn) <= 64 and cn.startswith("CalTopo TAK Bridge Setup (search-and-rescue")
    assert long_name in cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
