"""Autenticador WebAuthn de software para las pruebas: hace lo mismo que el celular (crear la llave y
firmar desafíos) con una llave P-256 real, sin simular la verificación del servidor."""

import base64
import hashlib
import json
import os
import struct

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def de_b64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Autenticador:
    def __init__(self, origen: str = "http://testserver", rp_id: str = "testserver", verifica_usuario: bool = True):
        self.origen, self.rp_id, self.uv = origen, rp_id, verifica_usuario
        self.llave = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.contador = 0

    def _flags(self, con_credencial: bool) -> int:
        return 0x01 | (0x04 if self.uv else 0) | (0x40 if con_credencial else 0)

    def _client_data(self, tipo: str, desafio: str) -> bytes:
        return json.dumps({"type": tipo, "challenge": desafio, "origin": self.origen, "crossOrigin": False}).encode()

    def crear(self, opciones: dict) -> dict:
        assert opciones["rp"]["id"] == self.rp_id
        pub = self.llave.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: pub.x.to_bytes(32, "big"), -3: pub.y.to_bytes(32, "big")})
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([self._flags(True)]) + struct.pack(">I", 0)
                + bytes(16) + struct.pack(">H", len(self.cred_id)) + self.cred_id + cose)
        cd = self._client_data("webauthn.create", opciones["challenge"])
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "attestationObject": b64u(att)}}

    def firmar(self, opciones: dict) -> dict:
        assert opciones["rpId"] == self.rp_id
        self.contador += 1
        auth = hashlib.sha256(self.rp_id.encode()).digest() + bytes([self._flags(False)]) + struct.pack(">I", self.contador)
        cd = self._client_data("webauthn.get", opciones["challenge"])
        firma = self.llave.sign(auth + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "authenticatorData": b64u(auth), "signature": b64u(firma)}}
