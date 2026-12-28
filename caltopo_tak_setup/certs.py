"""TAK certificates: reading a .p12 file from TAK Server, describing certificate files, and the page's own certificate."""
from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, pkcs12
from cryptography.x509.oid import NameOID

from caltopo_tak_bridge.files import disk_full, replace, write_new


class CertError(ValueError):
    pass


def read_p12(data: bytes, password: str):
    try:
        return pkcs12.load_key_and_certificates(data, password.encode("utf-8") or None)
    except ValueError as e:
        raise CertError("the file couldn't be opened: check the password, and that it is a .p12 file") from e


def read_pem_pair(cert_data: bytes, key_data: bytes, password: str):
    """A certificate and its private key as .pem files (the key may be in the same file)."""
    try:
        cert = x509.load_pem_x509_certificates(cert_data)[0]
    except (ValueError, IndexError) as e:
        raise CertError("the certificate file isn't a certificate in .pem form") from e
    try:
        key = serialization.load_pem_private_key(key_data, password.encode("utf-8") or None)
    except TypeError as e:
        if password:
            raise CertError("the key file has no password: leave the password box empty") from e
        raise CertError("the key file has a password: type it in the password box") from e
    except ValueError as e:
        raise CertError("the key file couldn't be opened: check the password, and that it is the .key for this certificate") from e
    if key.public_key().public_bytes(Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo) != \
            cert.public_key().public_bytes(Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo):
        raise CertError("that key doesn't belong to that certificate")
    return key, cert


def save_client(data: bytes, password: str, out_dir: Path, name: str, key_data: bytes | None = None,
                filename: str = "") -> tuple[Path, Path, dict]:
    """Save a group's certificate as the .pem and .key files the bridge reads. It takes TAK Server's .p12,
    or a .pem with its .key (key_data, or the key inside the same .pem)."""
    if key_data is not None or filename.lower().endswith((".pem", ".crt")) or data.lstrip().startswith(b"-----BEGIN"):
        key, cert = read_pem_pair(data, key_data if key_data else data, password)
    else:
        key, cert, _extra = read_p12(data, password)
    if not key or not cert:
        raise CertError("this file has no user certificate in it. Is it the server's truststore? Use that under TAK Server instead")
    if not isinstance(key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey)):
        raise CertError("that isn't a TAK certificate. Use the .p12 file the TAK admin gave you")
    out_dir.mkdir(parents=True, exist_ok=True)
    pem, kp = out_dir / f"{name}.pem", out_dir / f"{name}.key"
    _put_in_place({pem: (cert.public_bytes(Encoding.PEM), False),
                   kp: (key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()), True)})
    return pem, kp, describe_cert(cert)


def save_ca(data: bytes, password: str, filename: str, out: Path) -> dict:
    """Save TAK Server's certificate authority (a truststore .p12, or a .pem as it is)."""
    if filename.lower().endswith((".pem", ".crt")) or data.lstrip().startswith(b"-----BEGIN"):
        try:
            certs = x509.load_pem_x509_certificates(data)
        except ValueError as e:
            raise CertError("that file isn't a certificate in .pem form") from e
    else:
        key, cert, extra = read_p12(data, password)
        if key is not None:                  # a user's own certificate, loaded here by mistake
            raise CertError("that is a TAK user certificate (it has a private key), not the server's certificate "
                            "authority. Load it under Connections below. Here, load the TAK Server's truststore "
                            "(often called truststore-root.p12)")
        certs = ([cert] if cert else []) + list(extra or [])
    if not certs:
        raise CertError("no certificates found in that file")
    out.parent.mkdir(parents=True, exist_ok=True)
    _put_in_place({out: (b"".join(c.public_bytes(Encoding.PEM) for c in certs), False)})
    return describe_cert(certs[0]) | {"count": len(certs)}


def _put_in_place(files: dict[Path, tuple[bytes, bool]]) -> None:
    """Write each file in full beside its place first, and only then swap them in. A write that fails (a full
    disk) then leaves the files in use as they were, instead of an empty certificate the bridge would load.
    A swap that fails part way (a virus scanner holding the key open on Windows) puts back the ones already
    swapped, so the bridge never gets a new certificate with the old key, or no key at all."""
    news = {p: p.with_name(p.name + ".new") for p in files}
    try:
        for p, (data, private) in files.items():
            # A key is private from the first byte. Both are on the disk before they replace the ones in use.
            write_new(news[p], data, private)
    except OSError as e:
        _drop(news.values())
        raise CertError(f"it couldn't be saved ({e.strerror or e}), so the one in use is unchanged. "
                        + ("The disk is full: free some space, then load it again" if disk_full(e)
                           else "Try loading it again")) from e
    done: list[tuple[Path, Path | None]] = []
    try:
        for p, n in news.items():
            # The one in use is copied, not moved: it stays in place until the new one replaces it in one step.
            bak = _backup(p, files[p][1])
            replace(n, p)
            done.append((p, bak))
    except OSError as e:
        stuck = []
        for p, bak in reversed(done):
            # Put back by renaming the copy: that needs no disk space and writes nothing new.
            try:
                if bak is None:
                    p.unlink(missing_ok=True)
                else:
                    replace(bak, p)
            except OSError:
                stuck.append(p.name)
        _drop(news.values())
        why = "The disk is full: free some space, then load it again" if disk_full(e) else \
              "Another program may have had the file open: try loading it again"
        if stuck:
            raise CertError(f"it couldn't be put in place ({e.strerror or e}), and {', '.join(stuck)} couldn't be "
                            "put back as it was, so the certificate and key in use may not belong together. "
                            + why) from e
        raise CertError(f"it couldn't be put in place ({e.strerror or e}), so the one in use is unchanged. "
                        + why) from e


def _drop(paths) -> None:
    for n in paths:
        try:
            n.unlink(missing_ok=True)
        except OSError:
            pass


KEEP_OLD = 3      # earlier copies of a certificate or key kept beside it


def _backup(path: Path, private: bool = False) -> Path | None:
    """Keep a copy of the file being replaced as <name>.<time>.old, and only the newest few of those: each one
    of a key is a private key, and they would otherwise pile up with every certificate loaded."""
    bak = None
    if path.exists():
        stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
        bak = path.with_name(f"{path.name}.{stamp}.old")
        try:
            write_new(bak, path.read_bytes(), private, sync=False)
        except OSError:
            # A copy cut short (a full disk) is no copy: it would only push out a good one below.
            bak.unlink(missing_ok=True)
            raise
    old = sorted(path.parent.glob(path.name + ".*.old"))
    for p in old[:-KEEP_OLD]:
        try:
            p.unlink()
        except OSError:
            pass
    return bak


def _cn(name: x509.Name) -> str:
    v = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(v[0].value) if v else name.rfc4514_string()


def describe_cert(cert: x509.Certificate) -> dict:
    end = cert.not_valid_after_utc
    return {"name": _cn(cert.subject), "issuer": _cn(cert.issuer), "expires": end.strftime("%d %b %Y"),
            "days_left": (end - dt.datetime.now(dt.timezone.utc)).days}


def describe_file(path: str) -> dict:
    """{"name", "issuer", "expires", "days_left"} for a .pem file, or {"problem": ...}."""
    if not path:
        return {"problem": "not set"}
    try:
        certs = x509.load_pem_x509_certificates(Path(path).read_bytes())
    except FileNotFoundError:
        return {"problem": "file missing"}
    except OSError as e:          # a folder, or no right to read it
        return {"problem": f"can't be read ({e.strerror or e})"}
    except ValueError:
        return {"problem": "not a certificate file"}
    return describe_cert(certs[0]) | {"count": len(certs)}


def page_certificate(data_dir: Path) -> tuple[Path, Path]:
    """The page's own certificate for https. Made once, for this computer's names, valid 5 years."""
    cert_p, key_p = data_dir / "setup-page-cert.pem", data_dir / "setup-page-key.pem"
    if cert_p.exists() and key_p.exists():
        return cert_p, key_p
    host = socket.gethostname()
    names: list[x509.GeneralName] = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    for n in {host, socket.getfqdn()}:
        try:
            if n:
                names.append(x509.DNSName(n))
        except ValueError:
            pass        # a computer name with letters outside A to Z (such as "Büro-PC"): left out, not a crash
    try:
        for ip in {i[4][0] for i in socket.getaddrinfo(host, None, socket.AF_INET)}:
            if ip != "127.0.0.1":
                names.append(x509.IPAddress(ipaddress.ip_address(ip)))
    except OSError:
        pass
    key = ec.generate_private_key(ec.SECP256R1())
    # A certificate's name holds at most 64 characters, and a long computer name stopped the page from starting.
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"CalTopo TAK Bridge Setup ({host[:36]})")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=5 * 365))
            .add_extension(x509.SubjectAlternativeName(names), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_p, key_p
