"""Protect the bridge token with Windows DPAPI for the current Windows user."""
from __future__ import annotations

import base64
import ctypes as C
from ctypes import wintypes
import sys

from bridge import BridgeError

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DATA_BLOB(C.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", C.POINTER(C.c_ubyte))]


def _blob(data):
    buffer = C.create_string_buffer(data)
    return DATA_BLOB(len(data), C.cast(buffer, C.POINTER(C.c_ubyte))), buffer


class DPAPI:
    def __init__(self):
        if sys.platform != "win32":
            raise BridgeError("Windows credential protection must run on Windows.")
        self.crypt = C.windll.crypt32
        self.kernel = C.windll.kernel32

    def protect(self, text):
        raw, keep = _blob(text.encode("utf-8"))
        out = DATA_BLOB()
        if not self.crypt.CryptProtectData(C.byref(raw), "Notion Obsidian Bridge", None, None, None,
                                           CRYPTPROTECT_UI_FORBIDDEN, C.byref(out)):
            raise BridgeError("Windows could not protect the Notion token.")
        try:
            return base64.b64encode(C.string_at(out.pbData, out.cbData)).decode("ascii")
        finally:
            self.kernel.LocalFree(out.pbData)

    def unprotect(self, encoded):
        try:
            encrypted = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise BridgeError("The protected token file is damaged. Run Setup again.") from None
        raw, keep = _blob(encrypted)
        out = DATA_BLOB()
        if not self.crypt.CryptUnprotectData(C.byref(raw), None, None, None, None,
                                             CRYPTPROTECT_UI_FORBIDDEN, C.byref(out)):
            raise BridgeError("Windows could not unlock the Notion token for this user.")
        try:
            return C.string_at(out.pbData, out.cbData).decode("utf-8")
        finally:
            self.kernel.LocalFree(out.pbData)
