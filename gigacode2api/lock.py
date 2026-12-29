"""Exclusive process ownership for a local profile."""

import os

from .runner import Block


class Lock:
    def __init__(self, path):
        self.f = open(path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.f.fileno(), fcntl.LOCK_NB | fcntl.LOCK_EX)
        except OSError as e:
            self.f.close()
            raise Block(
                "Профиль занят другим процессом. Выберите другой --home или завершите первый процесс."
            ) from e

    def close(self):
        self.f.close()
