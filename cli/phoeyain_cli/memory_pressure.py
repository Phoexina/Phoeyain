"""Windows system-wide commit pressure for the local tray notification."""

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass


class PerformanceInformation(ctypes.Structure):
    _fields_ = [
        ('cb', wintypes.DWORD),
        *[(name, ctypes.c_size_t) for name in (
            'CommitTotal', 'CommitLimit', 'CommitPeak', 'PhysicalTotal', 'PhysicalAvailable',
            'SystemCache', 'KernelTotal', 'KernelPaged', 'KernelNonpaged', 'PageSize',
        )],
        ('HandleCount', wintypes.DWORD),
        ('ProcessCount', wintypes.DWORD),
        ('ThreadCount', wintypes.DWORD),
    ]


@dataclass(frozen=True)
class MemorySample:
    physical_used: int
    physical_total: int
    committed: int
    commit_limit: int


def system_memory():
    """Read physical and committed memory in one Windows API call."""
    if sys.platform != 'win32':
        return None
    query = ctypes.WinDLL('psapi', use_last_error=True).GetPerformanceInfo
    query.argtypes = (ctypes.POINTER(PerformanceInformation), wintypes.DWORD)
    query.restype = wintypes.BOOL
    info = PerformanceInformation()
    info.cb = ctypes.sizeof(info)
    if not query(ctypes.byref(info), info.cb) or not info.CommitLimit or not info.PhysicalTotal or not info.PageSize:
        return None
    return MemorySample(
        (info.PhysicalTotal - info.PhysicalAvailable) * info.PageSize,
        info.PhysicalTotal * info.PageSize,
        info.CommitTotal * info.PageSize,
        info.CommitLimit * info.PageSize,
    )


class CommitPressure:
    """Notify once at each threshold until usage recovers below 75%."""

    def __init__(self):
        self.notified_level = 0

    def update(self, used, limit):
        usage = used / limit
        if usage < .75:
            self.notified_level = 0
        level = 2 if usage >= .90 else 1 if usage >= .80 else 0
        if level <= self.notified_level:
            return None
        self.notified_level = level
        return level
