from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .config import DATA_DIR


class CredentialVault:
    """Encrypt provider keys at rest with a local or environment-supplied key.

    The default local key file protects casual database copies and accidental
    exposure, but it is not a substitute for OS disk encryption or a secret
    manager. Set ULTRON_MASTER_KEY for a separate secret store in production.
    """

    def __init__(self, data_dir: Path = DATA_DIR, *, key_domain: str = "") -> None:
        self.data_dir = data_dir
        # An empty domain preserves the original provider-key derivation. MCP
        # opts into a distinct domain so the same external master secret does
        # not make provider and MCP ciphertext interchangeable.
        self.key_domain = key_domain
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._fernet = Fernet(self._load_key())

    def _load_key(self) -> bytes:
        configured = os.getenv("ULTRON_MASTER_KEY", "").strip()
        if configured:
            domain = f"{self.key_domain}:" if self.key_domain else ""
            digest = hashlib.sha256(f"ultron-one:{domain}{configured}".encode("utf-8")).digest()
            return base64.urlsafe_b64encode(digest)

        key_path = self.data_dir / ".master.key"
        if key_path.exists():
            # Fernet accepts the 44-byte URL-safe base64 key itself; decoding
            # it here yields 32 raw bytes and causes startup to reject it.
            key = key_path.read_bytes().strip()
            try:
                Fernet(key)
            except Exception as exc:
                raise RuntimeError(f"Invalid credential key in {key_path}") from exc
            return key

        key = Fernet.generate_key()
        key_path.write_bytes(key)
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
        return key

    def rotate_local_key(self) -> bool:
        """Atomically replace a file-backed key after its credentials are cleared.

        Returns False for an externally managed ULTRON_MASTER_KEY, which this
        process must never attempt to modify. Existing ciphertext is intentionally
        not re-encrypted: callers use this only after deleting saved credentials.
        """
        if os.getenv("ULTRON_MASTER_KEY", "").strip():
            return False
        key = Fernet.generate_key()
        descriptor, temporary_name = tempfile.mkstemp(prefix=".master-rotate-", dir=self.data_dir)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(key)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                temporary.chmod(0o600)
            except OSError:
                pass
            os.replace(temporary, self.data_dir / ".master.key")
            self._fernet = Fernet(key)
            return True
        finally:
            if temporary.exists():
                temporary.unlink()

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise RuntimeError(
                "Saved provider key cannot be decrypted. Restore the original "
                "ULTRON_MASTER_KEY or .master.key, then re-enter the key."
            ) from exc

    @staticmethod
    def hint(plaintext: str) -> str:
        return f"•••• {plaintext[-4:]}" if len(plaintext) >= 4 else "••••••••"
