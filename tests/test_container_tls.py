from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import re
from pathlib import Path
import ssl


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_CERTIFICATES = {
    "globalsign_gcc_r6_alphassl_ca_2025.crt": (
        "GlobalSign GCC R6 AlphaSSL CA 2025",
        "a883559231f8388daf35ce41c8101040ae8fd9b656434247b9475af592cc08ca",
    ),
    "russian_trusted_root_ca.crt": (
        "Russian Trusted Root CA",
        "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31",
    ),
    "russian_trusted_sub_ca_2024.crt": (
        "Russian Trusted Sub CA",
        "2155785036c900dbb5f1bb2a1569c80c55595bd6bf94867a29bbddbc7d88a3f2",
    ),
}


def _common_name(subject: tuple) -> str:
    return next(value for rdn in subject for key, value in rdn if key == "commonName")


def test_vendored_production_tls_certificates_are_pinned_and_current() -> None:
    context = ssl.create_default_context()
    for filename, (expected_common_name, expected_fingerprint) in EXPECTED_CERTIFICATES.items():
        path = ROOT / "certs" / filename
        pem = path.read_text(encoding="ascii")
        der = ssl.PEM_cert_to_DER_cert(pem)
        if isinstance(der, str):
            der = der.encode("latin1")
        assert hashlib.sha256(der).hexdigest() == expected_fingerprint
        context.load_verify_locations(cafile=path)

        decoded = ssl._ssl._test_decode_cert(str(path))
        assert _common_name(decoded["subject"]) == expected_common_name
        expires = datetime.strptime(decoded["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
        assert expires > datetime.now(UTC) + timedelta(days=90)


def test_api_container_uses_the_combined_verified_ca_bundle() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "update-ca-certificates" in dockerfile
    assert "REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt" in dockerfile
    assert "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt" in dockerfile
    assert "COPY certs/globalsign_gcc_r6_alphassl_ca_2025.crt" in dockerfile
    assert "certs/russian_trusted_sub_ca_2024.crt" in dockerfile
    assert "certs/russian_trusted_sub_ca.crt" not in dockerfile
    assert "verify=false" not in dockerfile.lower()


def test_proxy_deployment_references_only_installed_current_certificates() -> None:
    workflow = (ROOT / ".github/workflows/regru-deploy.yml").read_text(encoding="utf-8")
    proxy = (ROOT / "WEB/torgi-public-proxy.caddy").read_text(encoding="utf-8")
    deployed = set(re.findall(r"certs/([\w]+\.crt)", workflow))
    trusted = set(re.findall(r"/etc/caddy/authorities/([\w]+\.crt)", proxy))
    assert deployed and trusted
    assert trusted <= deployed <= EXPECTED_CERTIFICATES.keys()
    for filename in deployed:
        assert (ROOT / "certs" / filename).is_file()
