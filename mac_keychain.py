"""Store only this bridge's token in macOS login Keychain, never command arguments."""
import ctypes as C
import sys
from bridge import BridgeError

SERVICE = b"NotionObsidianBridgePreview"
ACCOUNT = b"ReferenceReadOnlyPreview"


class Keychain:
    def __init__(self):
        if sys.platform != "darwin":
            raise BridgeError("Keychain setup must run on your Mac.")
        self.sec = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
        self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        void, u32, ptr = C.c_void_p, C.c_uint32, C.POINTER
        self.sec.SecKeychainFindGenericPassword.argtypes = [void, u32, void, u32, void, ptr(u32), ptr(void), ptr(void)]
        self.sec.SecKeychainFindGenericPassword.restype = C.c_int32
        self.sec.SecKeychainAddGenericPassword.argtypes = [void, u32, void, u32, void, u32, void, ptr(void)]
        self.sec.SecKeychainAddGenericPassword.restype = C.c_int32
        self.sec.SecKeychainItemModifyAttributesAndData.argtypes = [void, void, u32, void]
        self.sec.SecKeychainItemModifyAttributesAndData.restype = C.c_int32
        self.sec.SecKeychainItemFreeContent.argtypes = [void, void]
        self.sec.SecKeychainItemFreeContent.restype = C.c_int32
        self.cf.CFRelease.argtypes = [void]
        self.cf.CFRelease.restype = None

    def get(self):
        size, data = C.c_uint32(), C.c_void_p()
        result = self.sec.SecKeychainFindGenericPassword(None, len(SERVICE), SERVICE,
                    len(ACCOUNT), ACCOUNT, C.byref(size), C.byref(data), None)
        if result:
            raise BridgeError(f"Keychain access failed ({result}). Unlock login Keychain or run Setup again.")
        try:
            return C.string_at(data, size.value).decode("utf-8")
        finally:
            self.sec.SecKeychainItemFreeContent(None, data)

    def set(self, token):
        raw = token.encode("utf-8")
        item = C.c_void_p()
        result = self.sec.SecKeychainFindGenericPassword(None, len(SERVICE), SERVICE,
                    len(ACCOUNT), ACCOUNT, None, None, C.byref(item))
        if result == -25300:  # errSecItemNotFound
            result = self.sec.SecKeychainAddGenericPassword(None, len(SERVICE), SERVICE,
                        len(ACCOUNT), ACCOUNT, len(raw), raw, None)
        elif result == 0:
            try:
                result = self.sec.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)
            finally:
                self.cf.CFRelease(item)
        if result:
            raise BridgeError(f"Keychain storage failed ({result}); token was not saved to a file.")
