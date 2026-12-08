# SPDX-License-Identifier: MIT
"""Linux Unix socket addresses anchored to a verified private directory."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat


@contextmanager
def address(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Socket path must be absolute without parent traversal')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.parent.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError('Socket directory must be private and owned by this user')
        yield f'/proc/self/fd/{fd}/{path.name}'
    finally:
        os.close(fd)
