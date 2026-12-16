"""Native Windows executable trust checks. Unknown ACLs fail closed.

Only the current user, SYSTEM, Administrators and Windows TrustedInstaller may
modify a candidate binary or replace its path. No shell wrappers, network
drives, reparse points or permissive/null DACLs. Read-only ACEs are harmless.
"""

from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache
from pathlib import Path
import sys

TRUSTED_SYSTEM = frozenset(
    {
        "S-1-5-18",
        "S-1-5-32-544",
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
    }
)
# Generic write/all, DELETE, WRITE_DAC, WRITE_OWNER, file write/append/EA/attrs,
# and FILE_DELETE_CHILD. A higher ancestor need not forbid creating new
# siblings, but must forbid replacing existing children or rewriting its ACL.
REPLACE = 0x500D0040
MODIFY = REPLACE | 0x116
INHERIT_ONLY = 0x08
ALLOW, DENY = 0, 1


def acl_trusted(owner: str, aces: list[tuple[int, int, int, str]], user: str, *, ancestor=False) -> bool:
    trusted = TRUSTED_SYSTEM | {user}
    if owner not in trusted:
        return False
    mask = (REPLACE | 0x110) if ancestor else MODIFY
    for kind, flags, rights, sid in aces:
        if flags & INHERIT_ONLY or kind == DENY:
            continue
        # Object/callback/unknown ACEs are not interpreted: refuse them.
        if kind != ALLOW or (rights & mask and sid not in trusted):
            return False
    return True


class ACL_SIZE(C.Structure):
    _fields_ = [("count", W.DWORD), ("used", W.DWORD), ("free", W.DWORD)]


class ACE_HEADER(C.Structure):
    _fields_ = [("kind", C.c_ubyte), ("flags", C.c_ubyte), ("size", W.WORD)]


class SID_AND_ATTRIBUTES(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("attributes", W.DWORD)]


@lru_cache(maxsize=1)
def _api():
    if sys.platform != "win32":
        raise OSError("not Windows")
    a, k = C.WinDLL("advapi32", use_last_error=True), C.WinDLL("kernel32", use_last_error=True)
    P = C.c_void_p
    specs = (
        (
            a,
            "GetNamedSecurityInfoW",
            [W.LPWSTR, W.DWORD, W.DWORD, C.POINTER(P), P, C.POINTER(P), P, C.POINTER(P)],
            W.DWORD,
        ),
        (a, "GetAclInformation", [P, P, W.DWORD, W.DWORD], W.BOOL),
        (a, "GetAce", [P, W.DWORD, C.POINTER(P)], W.BOOL),
        (a, "ConvertSidToStringSidW", [P, C.POINTER(W.LPWSTR)], W.BOOL),
        (a, "OpenProcessToken", [W.HANDLE, W.DWORD, C.POINTER(W.HANDLE)], W.BOOL),
        (a, "GetTokenInformation", [W.HANDLE, W.DWORD, P, W.DWORD, C.POINTER(W.DWORD)], W.BOOL),
        (k, "GetCurrentProcess", [], W.HANDLE),
        (k, "CloseHandle", [W.HANDLE], W.BOOL),
        (k, "LocalFree", [P], P),
        (k, "GetDriveTypeW", [W.LPCWSTR], W.UINT),
    )
    for lib, name, args, ret in specs:
        f = getattr(lib, name)
        f.argtypes, f.restype = args, ret
    return a, k


def _sid(pointer) -> str:
    a, k = _api()
    value = W.LPWSTR()
    if not pointer or not a.ConvertSidToStringSidW(pointer, C.byref(value)):
        raise OSError("cannot read SID")
    try:
        return value.value
    finally:
        k.LocalFree(C.cast(value, C.c_void_p))


@lru_cache(maxsize=1)
def current_sid() -> str:
    a, k = _api()
    token, size = W.HANDLE(), W.DWORD()
    if not a.OpenProcessToken(k.GetCurrentProcess(), 8, C.byref(token)):
        raise OSError("cannot read process token")
    try:
        a.GetTokenInformation(token, 1, None, 0, C.byref(size))
        if not size.value or size.value > 65536:
            raise OSError("invalid token size")
        data = C.create_string_buffer(size.value)
        if not a.GetTokenInformation(token, 1, data, size, C.byref(size)):
            raise OSError("cannot read token user")
        return _sid(C.cast(data, C.POINTER(SID_AND_ATTRIBUTES)).contents.sid)
    finally:
        k.CloseHandle(token)


def _acl(path: Path):
    a, k = _api()
    owner, dacl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
    result = a.GetNamedSecurityInfoW(str(path), 1, 5, C.byref(owner), None, C.byref(dacl), None, C.byref(descriptor))
    try:
        if result or not owner.value or not dacl.value:
            raise OSError("missing Windows security descriptor or DACL")
        info = ACL_SIZE()
        if not a.GetAclInformation(dacl, C.byref(info), C.sizeof(info), 2) or info.count > 4096:
            raise OSError("invalid DACL")
        aces = []
        for i in range(info.count):
            ace = C.c_void_p()
            if (
                not a.GetAce(
                    dacl,
                    i,
                    C.byref(ace),
                )
                or not ace.value
            ):
                raise OSError("invalid ACE")
            h = ACE_HEADER.from_address(ace.value)
            if h.kind not in (ALLOW, DENY):
                aces.append((h.kind, h.flags, 0, ""))
                continue
            if h.size < 16:
                raise OSError("invalid ACE size")
            rights = W.DWORD.from_address(ace.value + 4).value
            aces.append((h.kind, h.flags, rights, _sid(ace.value + 8)))
        return _sid(owner), aces
    finally:
        if descriptor.value:
            k.LocalFree(descriptor)


def _fixed(path: Path) -> bool:
    # Reject UNC, device paths and alternate data streams before filesystem I/O.
    if not path.is_absolute() or len(path.drive) != 2 or path.drive[1] != ":" or ":" in str(path)[2:]:
        return False
    _, k = _api()
    return k.GetDriveTypeW(path.anchor) == 3  # DRIVE_FIXED


def safe_path(path: Path, *, ancestor=False) -> bool:
    try:
        if not _fixed(path) or path.lstat().st_file_attributes & 0x400:
            return False
        owner, aces = _acl(path)
        return acl_trusted(owner, aces, current_sid(), ancestor=ancestor)
    except (OSError, ValueError, AttributeError, RuntimeError, C.ArgumentError):
        return False


def trusted_binary(path: Path) -> bool:
    try:
        if path.suffix.lower() != ".exe" or not _fixed(path):
            return False
        # Inspect from root to leaf before following any component.
        if not all(safe_path(p, ancestor=True) for p in reversed(path.parents[1:])):
            return False
        return safe_path(path.parent) and safe_path(path) and path.is_file() and path.resolve(strict=True) == path
    except (OSError, ValueError, RuntimeError, AttributeError, C.ArgumentError):
        return False
