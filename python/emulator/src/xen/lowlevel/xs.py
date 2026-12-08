"""In-memory ``xen.lowlevel.xs`` replacement (see the package docstring).

The tree is module-global so that every connection handle in the process
sees the same state.  ``safecor_emulator.activate.install_fakes`` seeds it
(screen size, screen rotation, the domid convenience cache — ADR 0006).
"""

import threading

# Module-global state: path -> value (str).
_tree: dict[str, str] = {}
# (path, token) -> True
_watches: dict[tuple[str, str], bool] = {}
# Pending watch events: (path, token)
_events: list[tuple[str, str]] = []
_lock = threading.Lock()


def set_tree(tree: dict[str, str]) -> None:
    """Replaces the whole in-memory tree (drops watches and pending events)."""

    global _tree, _watches, _events
    with _lock:
        _tree = dict(tree)
        _watches = {}
        _events = []


def get_tree() -> dict[str, str]:
    """Returns a copy of the current tree."""

    with _lock:
        return dict(_tree)


def notify(path: str, token: str) -> None:
    """Enqueues a watch event (test helper)."""

    with _lock:
        _events.append((path, token))


class Error(RuntimeError):
    """Mirror of the real binding's ``Error`` (a ``RuntimeError`` subclass).

    The real C binding raises this class with ``args == (errno, message)``,
    carries **no** ``.errno`` attribute and its ``str()`` is the tuple
    (e.g. ``(22, 'Invalid argument')``).  The library must recognize this
    shape (run 25 finding D1), so this fake reproduces it exactly.
    """


def _error(errno_val: int, message: str) -> Error:
    """Builds the binding-shaped error (``str(e)`` = the tuple)."""

    return Error(errno_val, message)


class xs:
    """An in-memory XenStore connection."""

    def transaction_start(self) -> int:
        return 1

    def transaction_end(self, txn: int, abort: bool = False) -> int:
        return 0

    def read(self, txn: int, path: str):
        """Returns the node value as bytes, or None when absent."""

        with _lock:
            value = _tree.get(path)
        return None if value is None else value.encode()

    def ls(self, txn: int, path: str):
        """Returns the sorted list of direct child names, or None."""

        prefix = path.rstrip("/") + "/"
        with _lock:
            children = {
                key[len(prefix) :].split("/", 1)[0]
                for key in _tree
                if key.startswith(prefix)
            }
        return sorted(children) or None

    def write(self, txn: int, path: str, value: str) -> None:
        # Mirror libxenstore: an empty path component is rejected.
        if "//" in path:
            raise _error(22, "invalid path")  # EINVAL
        with _lock:
            _tree[path] = value

    def watch(self, path: str, token: str) -> None:
        with _lock:
            _watches[(path, token)] = True

    def remove(self, txn: int, path: str) -> None:
        """Deletes a node and its whole subtree (libxenstore ``xs_remove``).

        Raises ``Error`` (the binding's ``RuntimeError`` subclass) when the
        node does not exist, like the binding.
        Enqueues watch events for every watch attached to the deleted path
        itself or to one of its ancestors (a watch on a directory fires
        when a node under it is deleted; the watches of the deleted
        subtree die with it, as in the real XenStore).
        """

        with _lock:
            prefix = path.rstrip("/")
            subtree = [k for k in _tree if k == prefix or k.startswith(prefix + "/")]
            if not subtree:
                raise _error(22, f"node {path} does not exist")  # EINVAL
            for key in subtree:
                del _tree[key]
            for wpath, token in list(_watches):
                wp = wpath.rstrip("/")
                if wp == prefix or prefix.startswith(wp + "/"):
                    _events.append((path, token))

    def read_watch(self):
        """Blocks (polling) until a watch event arrives, like the real
        binding.  The calling thread is a daemon in the library."""

        while True:
            with _lock:
                if _events:
                    return _events.pop(0)
            threading.Event().wait(0.01)
