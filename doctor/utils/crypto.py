from __future__ import annotations

import hmac
import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"COMFYUI_DOCTOR"
MAGIC_V1 = b"COMFYUI_DOCTO"
VERSION = 1
HEADER_STRUCT_V2 = struct.Struct(">14sBBQBBH")
HEADER_STRUCT_V1 = struct.Struct(">13sBBQBBH")
HMAC_LEN = 32
TAG_LEN = 16
DEFAULT_SECRET = b"comfyui-doctor-secret"

assert len(MAGIC) == 14
assert HEADER_STRUCT_V2.size == (len(MAGIC) + 1 + 1 + 8 + 1 + 1 + 2)


class DoctorCryptoError(RuntimeError):
    pass


@dataclass
class DoctorHeader:
    version: int
    flags: int
    created_at: int
    salt: bytes
    nonce: bytes
    hmac_len: int
    header_format: str = "v2"


def _derive_keys(secret: bytes, salt: bytes) -> tuple[bytes, bytes]:
    kdf = Scrypt(
        salt=salt,
        length=64,
        n=2**14,
        r=8,
        p=1,
    )
    key_material = kdf.derive(secret)
    return key_material[:32], key_material[32:]


def _header_bytes(
    *,
    version: int,
    flags: int,
    created_at: int,
    salt: bytes,
    nonce: bytes,
    hmac_len: int,
    header_struct: struct.Struct = HEADER_STRUCT_V2,
    magic: bytes = MAGIC,
) -> bytes:
    return header_struct.pack(
        magic,
        version,
        flags,
        created_at,
        len(salt),
        len(nonce),
        hmac_len,
    )


def _read_exact(handle: BinaryIO, size: int) -> bytes:
    data = handle.read(size)
    if len(data) != size:
        raise DoctorCryptoError("Unexpected end of file")
    return data


def _read_header(
    handle: BinaryIO,
) -> tuple[struct.Struct, bytes, int, int, int, int, int, int]:
    handle.seek(0)
    header_bytes = _read_exact(handle, HEADER_STRUCT_V2.size)
    magic, version, flags, created_at, salt_len, nonce_len, hmac_len = HEADER_STRUCT_V2.unpack(
        header_bytes
    )
    if magic == MAGIC:
        return (
            HEADER_STRUCT_V2,
            header_bytes,
            version,
            flags,
            created_at,
            salt_len,
            nonce_len,
            hmac_len,
        )

    handle.seek(0)
    header_bytes = _read_exact(handle, HEADER_STRUCT_V1.size)
    magic, version, flags, created_at, salt_len, nonce_len, hmac_len = HEADER_STRUCT_V1.unpack(
        header_bytes
    )
    if magic == MAGIC_V1:
        return (
            HEADER_STRUCT_V1,
            header_bytes,
            version,
            flags,
            created_at,
            salt_len,
            nonce_len,
            hmac_len,
        )

    raise DoctorCryptoError("Invalid doctor magic")


def encrypt_file(
    input_path: Path,
    output_path: Path,
    *,
    secret: bytes = DEFAULT_SECRET,
    flags: int = 0,
) -> DoctorHeader:
    salt = os.urandom(16)
    nonce = os.urandom(12)
    created_at = int(time.time())
    enc_key, mac_key = _derive_keys(secret, salt)

    header = _header_bytes(
        version=VERSION,
        flags=flags,
        created_at=created_at,
        salt=salt,
        nonce=nonce,
        hmac_len=HMAC_LEN,
        header_struct=HEADER_STRUCT_V2,
        magic=MAGIC,
    )

    cipher = Cipher(algorithms.AES(enc_key), modes.GCM(nonce))
    encryptor = cipher.encryptor()
    hmac_ctx = hmac.new(mac_key, digestmod=hashes.SHA256().name)

    with input_path.open("rb") as source, output_path.open("wb") as target:
        target.write(header)
        target.write(salt)
        target.write(nonce)
        hmac_ctx.update(header)
        hmac_ctx.update(salt)
        hmac_ctx.update(nonce)

        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            encrypted = encryptor.update(chunk)
            if encrypted:
                target.write(encrypted)
                hmac_ctx.update(encrypted)

        final = encryptor.finalize()
        if final:
            target.write(final)
            hmac_ctx.update(final)

        tag = encryptor.tag
        target.write(tag)
        hmac_ctx.update(tag)

        digest = hmac_ctx.digest()
        target.write(digest)

    return DoctorHeader(
        version=VERSION,
        flags=flags,
        created_at=created_at,
        salt=salt,
        nonce=nonce,
        hmac_len=HMAC_LEN,
        header_format="v2",
    )


def decrypt_file(
    input_path: Path,
    output_path: Path,
    *,
    secret: bytes = DEFAULT_SECRET,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> DoctorHeader:
    total_size = input_path.stat().st_size
    with input_path.open("rb") as handle:
        (
            header_struct,
            header_bytes,
            version,
            flags,
            created_at,
            salt_len,
            nonce_len,
            hmac_len,
        ) = _read_header(handle)
        if version != VERSION:
            raise DoctorCryptoError(f"Unsupported doctor version: {version}")

        salt = _read_exact(handle, salt_len)
        nonce = _read_exact(handle, nonce_len)
        header_total_len = header_struct.size + salt_len + nonce_len
        ciphertext_len = total_size - header_total_len - hmac_len
        if ciphertext_len <= TAG_LEN:
            raise DoctorCryptoError("Ciphertext too short")

        enc_key, mac_key = _derive_keys(secret, salt)
        hmac_ctx = hmac.new(mac_key, digestmod=hashes.SHA256().name)
        hmac_ctx.update(header_bytes)
        hmac_ctx.update(salt)
        hmac_ctx.update(nonce)

        temp_path = output_path.with_suffix(".cipher")
        with temp_path.open("wb") as temp_out:
            remaining = ciphertext_len
            read_total = 0
            while remaining:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise DoctorCryptoError("Unexpected end of ciphertext")
                remaining -= len(chunk)
                read_total += len(chunk)
                temp_out.write(chunk)
                hmac_ctx.update(chunk)
                if progress_cb:
                    progress_cb("verify", read_total, ciphertext_len)

            expected_hmac = _read_exact(handle, hmac_len)

        actual_hmac = hmac_ctx.digest()
        if not hmac.compare_digest(actual_hmac, expected_hmac):
            temp_path.unlink(missing_ok=True)
            raise DoctorCryptoError("Doctor package failed integrity check")

    with temp_path.open("rb") as temp_in, output_path.open("wb") as target:
        data_size = ciphertext_len - TAG_LEN
        if data_size < 0:
            temp_path.unlink(missing_ok=True)
            raise DoctorCryptoError("Ciphertext missing tag")

        temp_in.seek(data_size)
        tag = temp_in.read(TAG_LEN)
        temp_in.seek(0)

        cipher = Cipher(algorithms.AES(enc_key), modes.GCM(nonce, tag))
        decryptor = cipher.decryptor()
        remaining = data_size
        read_total = 0
        while remaining:
            chunk = temp_in.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            read_total += len(chunk)
            decrypted = decryptor.update(chunk)
            if decrypted:
                target.write(decrypted)
            if progress_cb:
                progress_cb("decrypt", read_total, data_size)
        final = decryptor.finalize()
        if final:
            target.write(final)

    temp_path.unlink(missing_ok=True)
    return DoctorHeader(
        version=version,
        flags=flags,
        created_at=created_at,
        salt=salt,
        nonce=nonce,
        hmac_len=hmac_len,
        header_format="v1" if header_struct is HEADER_STRUCT_V1 else "v2",
    )
