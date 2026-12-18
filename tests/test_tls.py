"""Use disposable certificates with a local TLS gRPC Milvus endpoint."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import grpc
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pymilvus.client.grpc_handler import GrpcHandler
from pymilvus.grpc_gen import milvus_pb2, milvus_pb2_grpc

from om_milvus.errors import ConfigurationError

from .test_options import parse


def _certificate(name, issuer=None, usage=None):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer[0].subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
    )
    if usage:
        builder = builder.add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
    if usage == ExtendedKeyUsageOID.SERVER_AUTH:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
        )
    return builder.sign(issuer[1] if issuer else key, hashes.SHA256()), key


def _pem(pair):
    cert, key = pair
    return (
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        cert.public_bytes(serialization.Encoding.PEM),
    )


@pytest.mark.parametrize("client", [False, True])
def test_grpc_handshake_with_private_root(tmp_path, client):
    ca = _certificate("test-ca")
    _, root = _pem(ca)
    server_cert = _pem(_certificate("milvus.test", ca, ExtendedKeyUsageOID.SERVER_AUTH))
    key, cert = _pem(_certificate("reader", ca, ExtendedKeyUsageOID.CLIENT_AUTH))

    def pem(name, body):
        path = tmp_path / name
        path.write_bytes(body)
        return str(path)

    tls = {"caPemPath": pem("root.pem", root), "serverName": "milvus.test"}
    if client:
        tls.update(clientPemPath=pem("client.pem", cert), clientKeyPath=pem("client.key", key))

    class Directory(milvus_pb2_grpc.MilvusServiceServicer):
        def ShowCollections(self, request, context):
            if client and context.peer_identities() != [b"reader"]:
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "client certificate required")
            return milvus_pb2.ShowCollectionsResponse(collection_names=["fabric"])

    with ThreadPoolExecutor(max_workers=1) as workers:
        server = grpc.server(workers)
        milvus_pb2_grpc.add_MilvusServiceServicer_to_server(Directory(), server)
        credentials = grpc.ssl_server_credentials(
            [server_cert], root_certificates=root, require_client_auth=client
        )
        port = server.add_secure_port("127.0.0.1:0", credentials)
        server.start()
        try:
            opts = parse(uri=f"https://127.0.0.1:{port}", authType="none", **tls)
            with patch("grpc.ssl_channel_credentials", wraps=grpc.ssl_channel_credentials) as build:
                handler = GrpcHandler(**opts.connection("default"))
            try:
                build.assert_called_once_with(
                    root_certificates=root,
                    private_key=key if client else None,
                    certificate_chain=cert if client else None,
                )
                assert handler.list_collections(timeout=3) == ["fabric"]
            finally:
                handler.close()
        finally:
            server.stop(0).wait()


def test_system_trust_supplies_no_local_pem():
    with patch("grpc.ssl_channel_credentials", wraps=grpc.ssl_channel_credentials) as build:
        handler = GrpcHandler(**parse(authType="none").connection("default"))
    try:
        build.assert_called_once_with(root_certificates=None, private_key=None, certificate_chain=None)
    finally:
        handler.close()


@pytest.mark.parametrize(
    "settings",
    [
        {"clientKeyPath": "fake.key", "clientPemPath": "fake.pem"},
        {"clientKeyPath": "fake.key", "caPemPath": "root.pem"},
        {"clientPemPath": "fake.pem", "caPemPath": "root.pem"},
    ],
)
def test_incomplete_bundles_fail_without_disclosing_paths(settings):
    with pytest.raises(ConfigurationError, match="INCOMPLETE_MTLS") as error:
        parse(**settings)
    assert "fake" not in str(error.value)
