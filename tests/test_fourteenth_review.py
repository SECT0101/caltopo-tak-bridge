"""The fourteenth review: certificates running out, old positions TAK Server passes on, and memory the
setup page keeps while it runs for weeks."""
import datetime as dt
import logging


from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from caltopo_tak_bridge import cot, positions
from caltopo_tak_bridge.config import DEFAULTS, merge
from caltopo_tak_bridge.tak import days_left, warn_expiry
from caltopo_tak_setup import web as w


def _cert(path, days):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bridge")])
    now = dt.datetime.now(dt.timezone.utc)
    end = now + dt.timedelta(days=days)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(min(now, end) - dt.timedelta(days=400)).not_valid_after(end)
            .sign(key, hashes.SHA256()))
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(path)


def test_the_bridge_says_when_a_certificate_has_run_out_or_soon_will(tmp_path, caplog):
    old, soon, fine = _cert(tmp_path / "old.pem", -3), _cert(tmp_path / "soon.pem", 10), _cert(tmp_path / "fine.pem", 300)
    assert days_left(old) < 0 and 0 <= days_left(soon) < 30 and days_left(str(tmp_path / "none.pem")) is None
    with caplog.at_level(logging.WARNING):
        warn_expiry("The certificate for TAK connection main", old)
        warn_expiry("The certificate for TAK connection tracks", soon)
        warn_expiry("The certificate for TAK connection spare", fine)
    assert "main (" in caplog.text and "expired 3 day(s) ago" in caplog.text
    assert "tracks (" in caplog.text and "expires in" in caplog.text and "spare" not in caplog.text


def test_the_status_screen_warns_about_certificates(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"ca_file": _cert(tmp_path / "ca.pem", 400),
                                   "channels": {"main": {"cert_file": _cert(tmp_path / "main.pem", -1)},
                                                "tracks": {"cert_file": _cert(tmp_path / "tracks.pem", 5)},
                                                "spare": {"cert_file": ""}}}})
    html = w._cert_warnings(cfg)
    assert "TAK connection main expired on" in html and "TAK connection tracks expires on" in html
    assert "certificate authority" not in html and "spare" not in html
    cfg["tak"]["channels"] = {"main": {"cert_file": _cert(tmp_path / "ok.pem", 200)}}
    assert w._cert_warnings(cfg) == ""


def _pli(stale):
    return (f'<event version="2.0" uid="A" type="a-f-G-U-C" how="m-g" stale="{stale}"><point lat="36.1" lon="-86"/>'
            '<detail><contact callsign="Alpha 1"/><__group name="Cyan"/></detail></event>')


def test_an_old_position_tak_server_passes_on_isnt_sent_as_where_someone_is_now():
    """On connecting, TAK Server can pass on a user's last position from long ago. Sent to CalTopo it showed
    as a new point at an old spot."""
    long_ago = cot.iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2))
    a_bit_ago = cot.iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=20))     # a phone's clock a little off
    later = cot.iso(dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5))
    assert positions.parse_pli(_pli(long_ago)) is None
    assert positions.parse_pli(_pli(a_bit_ago)) is not None
    assert positions.parse_pli(_pli(later)) is not None
    assert positions.parse_pli(_pli("not a time")) is not None


def test_messages_nobody_came_back_to_read_dont_pile_up(tmp_path):
    (tmp_path / "config.yaml").write_text("{}")
    page = w.Page(tmp_path / "config.yaml")
    for i in range(2000):
        page.flash(f"token{i}", "good", "Saved.")
    assert len(page.flashes) <= 500 and "token1999" in page.flashes
    page.flash("token1999", "good", "Again.")
    assert page.flashes["token1999"] == [("good", "Saved."), ("good", "Again.")]

