"""Generate a private CA and separate server identities for one deployment."""
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def issue(directory: Path, ip: str):
    address = IPv4Address(ip)
    now = datetime.now(timezone.utc)
    directory.mkdir(mode=0o700)
    pem = serialization.Encoding.PEM

    def key():
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def name(label):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])

    ca_key = key()
    issuer = name("Smart Gardening local CA")
    issuer_id = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())

    def base(subject, public, days):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                .public_key(public).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=10))
                .not_valid_after(now + timedelta(days=days))
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(issuer_id), False))

    ca = (base(issuer, ca_key.public_key(), 3650)
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
          .sign(ca_key, hashes.SHA256()))
    (directory / "ca.crt").write_bytes(ca.public_bytes(pem))
    for service in ("broker", "backend"):
        private = key()
        names = [x509.DNSName("localhost"), x509.DNSName(service),
                 x509.IPAddress(IPv4Address("127.0.0.1"))]
        if not address.is_loopback:
            names.append(x509.IPAddress(address))
        # Older ESP32 TLS stacks match the textual address as a DNS name.
        names.append(x509.DNSName(str(address)))
        cert = (base(name(service), private.public_key(), 365)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                .add_extension(x509.SubjectAlternativeName(names), False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .sign(ca_key, hashes.SHA256()))
        (directory / f"{service}.crt").write_bytes(cert.public_bytes(pem))
        path = directory / f"{service}.key"
        path.write_bytes(private.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        path.chmod(0o600)
    # The CA signing key is intentionally never written to disk.
    return ca.public_bytes(pem).decode("ascii")
