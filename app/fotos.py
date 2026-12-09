"""Fotos de personas (autorizadas a retirar y evidencia en portería).

- Se aceptan JPEG, PNG o WebP. Se vuelven a codificar como JPEG de máximo 640 px, sin metadatos
  (se quitan EXIF y la ubicación GPS que traen las fotos del celular).
- Se guardan cifradas con AES-256-GCM: quien tenga acceso al bucket o al disco no ve las caras.
- En la demo, las personas ficticias usan ilustraciones generadas ("ilustracion:N"), nunca fotos reales.
"""

import base64
import hashlib
import io
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageDraw, ImageOps

from app.archivos import ArchivoRechazado

LADO_MAXIMO = 640
TAMANO_MAXIMO = 8 * 1024 * 1024
PREFIJO_ILUSTRACION = "ilustracion:"
_FORMATOS = {"JPEG", "PNG", "WEBP"}


@dataclass
class FotoLista:
    contenido: bytes  # JPEG limpio, sin cifrar
    sha256: str


def preparar(contenido: bytes) -> FotoLista:
    """Valida y limpia una foto subida. Lanza ArchivoRechazado si no es una imagen válida."""
    if not contenido:
        raise ArchivoRechazado("Falta la foto.")
    if len(contenido) > TAMANO_MAXIMO:
        raise ArchivoRechazado("La foto supera 8 MB.")
    try:
        with Image.open(io.BytesIO(contenido)) as original:
            if original.format not in _FORMATOS:
                raise ArchivoRechazado("La foto debe ser JPG, PNG o WebP.")
            original.load()
            imagen = ImageOps.exif_transpose(original).convert("RGB")
    except (OSError, Image.DecompressionBombError):
        raise ArchivoRechazado("La foto está dañada o es demasiado grande.") from None
    imagen.thumbnail((LADO_MAXIMO, LADO_MAXIMO))
    # Imagen nueva con solo los píxeles: no hereda EXIF, GPS ni comentarios
    limpia = Image.new("RGB", imagen.size)
    limpia.paste(imagen)
    salida = io.BytesIO()
    limpia.save(salida, format="JPEG", quality=82)
    datos = salida.getvalue()
    return FotoLista(datos, hashlib.sha256(datos).hexdigest())


def _aes(clave_b64: str) -> AESGCM:
    return AESGCM(base64.urlsafe_b64decode(clave_b64))


def cifrar(datos: bytes, clave_b64: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + _aes(clave_b64).encrypt(nonce, datos, b"foto")


def descifrar(datos: bytes, clave_b64: str) -> bytes:
    return _aes(clave_b64).decrypt(datos[:12], datos[12:], b"foto")


def guardar(almacen, foto: FotoLista, clave_b64: str) -> str:
    clave = almacen.nueva_clave()
    almacen.guardar(clave, cifrar(foto.contenido, clave_b64))
    return clave


def leer(almacen, clave: str, clave_b64: str) -> bytes | None:
    """Devuelve el JPEG, o None si el archivo ya no existe (p. ej., disco temporal de la demo)."""
    if clave.startswith(PREFIJO_ILUSTRACION):
        numero, _, genero = clave.removeprefix(PREFIJO_ILUSTRACION).partition(":")
        return ilustracion(int(numero), genero=genero or None)
    try:
        return descifrar(almacen.leer(clave), clave_b64)
    except (FileNotFoundError, KeyError):
        return None
    except Exception as e:  # el cliente S3 lanza sus propias excepciones cuando no existe
        if type(e).__name__ in ("NoSuchKey", "ClientError"):
            return None
        raise


FEMENINOS = {"madre", "abuela", "tía", "hermana", "vecina", "madrina", "prima"}


def genero_de(parentesco: str) -> str:
    return "f" if parentesco.strip().lower() in FEMENINOS else "m"


# ---------- Retratos ilustrados para las personas ficticias de la demo ----------

_PIELES = ["#f1c7a5", "#e0a67f", "#c68a62", "#9c6644", "#7a4b2f", "#f5d6bd"]
_CABELLOS = ["#2b1d14", "#4a3020", "#6b4a2b", "#1c1c1c", "#8a5a33", "#b08d57", "#d9d4cf"]
_FONDOS = ["#dfe7f5", "#e6efe2", "#f4e6d8", "#ece4f3", "#f1ece0", "#dceef0"]
_ROPA = ["#3b5998", "#2f7d6d", "#8c3b3b", "#5a5a7a", "#b5762f", "#4d6b2f", "#7a3f6b"]


def ilustracion(semilla: int, lado: int = 480, genero: str | None = None) -> bytes:
    """Retrato tipo carné, dibujado (no es una persona real). Mismo número, mismo retrato.
    `genero` ("f" o "m") solo orienta el peinado y la barba, para que coincida con el parentesco."""
    r = semilla * 2654435761 % 2**32
    piel, cabello = _PIELES[r % 6], _CABELLOS[(r >> 3) % 7]
    fondo, ropa = _FONDOS[(r >> 6) % 6], _ROPA[(r >> 9) % 7]
    largo, lentes, barba = (r >> 12) % 3 == 0, (r >> 14) % 4 == 0, (r >> 16) % 5 == 0
    if genero == "f":
        largo, barba = True, False
    elif genero == "m":
        largo = False
    s = lado / 240
    im = Image.new("RGB", (lado, lado), fondo)
    d = ImageDraw.Draw(im)

    def caja(x0, y0, x1, y1):
        return [x0 * s, y0 * s, x1 * s, y1 * s]

    if largo:
        d.rounded_rectangle(caja(68, 60, 172, 190), radius=40 * s, fill=cabello)
    d.ellipse(caja(40, 175, 200, 300), fill=ropa)  # hombros
    d.rectangle(caja(104, 150, 136, 190), fill=piel)  # cuello
    d.ellipse(caja(78, 62, 162, 162), fill=piel)  # cara
    d.chord(caja(74, 52, 166, 128), 180, 360, fill=cabello)  # pelo
    for x in (101, 131):
        d.ellipse(caja(x, 105, x + 8, 113), fill="#2a2a2a")
    d.arc(caja(106, 124, 134, 142), 20, 160, fill="#7a3b2e", width=max(2, int(2 * s)))
    if lentes:
        for x in (94, 124):
            d.rounded_rectangle(caja(x, 99, x + 22, 118), radius=5 * s, outline="#333", width=max(2, int(2 * s)))
        d.line(caja(116, 107, 124, 107), fill="#333", width=max(2, int(2 * s)))
    if barba and not largo:
        d.chord(caja(84, 110, 156, 168), 0, 180, fill=cabello)
        d.ellipse(caja(108, 124, 132, 138), fill=piel)
    salida = io.BytesIO()
    im.save(salida, format="JPEG", quality=88)
    return salida.getvalue()
