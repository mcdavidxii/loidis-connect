"""Session-local CSV buffers; these objects never resolve to filesystem paths."""

import io


class MemoryFile:
    def __init__(self, name):
        self.name = name
        self.content = None

    def __str__(self):
        return self.name

    def exists(self):
        return self.content is not None

    def read_bytes(self):
        if self.content is None:
            raise FileNotFoundError(self.name)
        return self.content.encode("utf-8")

    def open(self, mode="r", newline=None, encoding=None):
        if mode != "w":
            raise ValueError("Memory report buffers support writing only.")
        target = self

        class Writer(io.StringIO):
            def close(self):
                if not self.closed:
                    target.content = self.getvalue()
                super().close()

        return Writer(newline=newline)


class MemoryDirectory:
    name = "session memory"

    def __init__(self):
        self.files = {}

    def __truediv__(self, name):
        return self.files.setdefault(name, MemoryFile(name))

    def __str__(self):
        return self.name
