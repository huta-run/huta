"""Reading a target's data volume for a dev box (docs/PLAN-data-files.md, D1): `statvfs` with a
deadline, and the confined walker behind `huta data du|ls`. D2 and D3 (planned) reuse it.

Why a forked child for each read: a volume a backup has frozen (`fsfreeze`) blocks `statvfs`
and every lookup until it thaws, so a read must never run in huta's own process without a
deadline. The walker's child also gives up root before it looks at a name the app made:

  1. it closes every fd but its answer pipe (stdin/out/err go to /dev/null);
  2. it opens the mount point (a root-only path huta made) and checks the fd's device is the
     volume's loop device;
  3. PR_SET_DUMPABLE 0, PR_SET_NO_NEW_PRIVS, rlimits (fds, memory, cpu, no file writes, no
     core), then setgroups([]), setresgid and setresuid to the project's uid, and
     PR_SET_DUMPABLE 0 again (a uid change resets it to fs.suid_dumpable);
  4. it resolves the asked directory from the mount fd with openat2 (RESOLVE_BENEATH,
     NO_SYMLINKS, NO_MAGICLINKS, NO_XDEV; refused where the kernel lacks it), and every
     directory below the same way, one name at a time;
  5. it walks with os.scandir on fds and lstat only: a fifo or device is counted, never opened;
     a symlink is counted as itself, never followed; lost+found is skipped.

So a bug or a hostile tree (a symlink to /etc, a bind mount, a name with a newline) can read
no more than the app itself could, and never leaves the volume. The child answers one JSON
object over the pipe; the parent kills it at the deadline.

The parent runs as root on the host. In the tests it runs as an ordinary user: there is no
uid to give up then (the drop is done only when the process is root), and everything else is
the same code.
"""

from __future__ import annotations

import ctypes
import errno
import heapq
import json
import os
import resource
import select
import signal
import stat
import threading
import time
import warnings

ENTRIES = 200_000          # entries one du/ls looks at
SECONDS = 20               # and the time it may take
STATVFS_SECONDS = 5        # a frozen volume blocks statvfs: give up after this
SLACK = 5                  # the parent waits this much longer than the child's own budget
ANSWER_MAX = 4 << 20       # bytes of JSON a child may send back
MAX_NEST = 200             # directories deeper than this are not walked (the answer says so)
DU_DIRS, DU_FILES, LS_MAX = 40, 20, 500
PATH_MAX_BYTES, NAME_MAX_BYTES = 1024, 255
SKIP_TOP = ("lost+found",)

# openat2(2): struct open_how and the RESOLVE_* flags (linux/openat2.h). The syscall number is
# 437 on every architecture huta runs on (x86_64, aarch64).
SYS_OPENAT2 = 437
RESOLVE_NO_XDEV, RESOLVE_NO_MAGICLINKS, RESOLVE_NO_SYMLINKS, RESOLVE_BENEATH = 0x01, 0x02, 0x04, 0x08
RESOLVE = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
PR_SET_DUMPABLE, PR_SET_NO_NEW_PRIVS = 4, 38


class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64)]


_LIBC = ctypes.CDLL(None, use_errno=True)       # loaded here: never in a forked child


class DataFsError(Exception):
    """A refusal a box may read (no path outside the volume, no errno text from the host)."""


def check_rel(path: str) -> list[str]:
    """A directory a box names, relative to the data path: its components. "" is the top.
    At most 1024 bytes; components 1..255 bytes; no NUL, no "." or "..", no leading "/"; one
    trailing "/" is allowed (`cache/`). The host never opens this string as a path."""
    if not isinstance(path, str):
        raise DataFsError("the directory must be a string")
    raw = path.encode("utf-8", "surrogateescape")
    if len(raw) > PATH_MAX_BYTES:
        raise DataFsError(f"the directory is longer than {PATH_MAX_BYTES} bytes")
    if "\0" in path:
        raise DataFsError("the directory holds a NUL character")
    if path.startswith("/"):
        raise DataFsError("the directory is relative to the data path: no leading /")
    if path in ("", "/"):
        return []
    parts = (path[:-1] if path.endswith("/") else path).split("/")
    for p in parts:
        if p in ("", ".", ".."):
            raise DataFsError("the directory may not hold an empty, . or .. component")
        if len(p.encode("utf-8", "surrogateescape")) > NAME_MAX_BYTES:
            raise DataFsError(f"a component of the directory is longer than {NAME_MAX_BYTES} bytes")
    return parts


# ------------------------------------------------------------------ a child with a deadline

def _reap(pid: int) -> None:
    """Collect a killed child. One stuck in a frozen filesystem dies only when it thaws: a
    daemon thread waits for it, so no zombie is left behind and nothing here blocks."""
    try:
        if os.waitpid(pid, os.WNOHANG)[0]:
            return
    except ChildProcessError:
        return

    def wait():
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
    threading.Thread(target=wait, daemon=True, name="huta-datafs-reap").start()


def in_child(fn, timeout: float, confine=None) -> dict:
    """Run fn() in a forked child; its dict comes back as JSON over a pipe. None-free: a
    child that dies, answers garbage or misses the deadline is a DataFsError. confine(w) runs
    first in the child (closing fds, giving up rights) and gets the pipe's write end."""
    r, w = os.pipe()
    with warnings.catch_warnings():
        # A thread left behind by an abandoned Telegram or HTTP call makes Python warn about
        # fork. The child only makes system calls through modules loaded before the fork
        # (json, os, resource, ctypes) and leaves with os._exit, so it can't wait on a lock
        # such a thread holds.
        warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*fork")
        pid = os.fork()
    if pid == 0:                     # the child: no return, no exception escapes, no finally
        code = 0
        try:
            os.close(r)
            if confine is not None:
                confine(w)
            out = json.dumps(fn(), ensure_ascii=True).encode()
        except DataFsError as e:
            out = json.dumps({"error": str(e)}).encode()
        except BaseException as e:  # noqa: BLE001 — the type only: no path, no errno text
            out = json.dumps({"error": f"the walk failed ({type(e).__name__})"}).encode()
            code = 1
        try:
            view = memoryview(out)
            while view:
                view = view[os.write(w, view):]
        except BaseException:  # noqa: BLE001
            code = 2
        os._exit(code)
    os.close(w)
    end = time.monotonic() + timeout
    buf, done = bytearray(), False
    try:
        while not done:
            left = end - time.monotonic()
            if left <= 0:
                break
            ready, _w, _x = select.select([r], [], [], left)
            if not ready:
                continue
            chunk = os.read(r, 1 << 16)
            if not chunk:
                done = True
            elif len(buf) + len(chunk) > ANSWER_MAX:
                break
            else:
                buf += chunk
    finally:
        os.close(r)
    if not done:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _reap(pid)
        raise DataFsError("timeout")
    os.waitpid(pid, 0)
    try:
        ans = json.loads(buf)
    except ValueError:
        raise DataFsError("the walk gave no answer") from None
    if not isinstance(ans, dict):
        raise DataFsError("the walk gave no answer")
    if "error" in ans:
        raise DataFsError(str(ans["error"])[:300])
    return ans


def statvfs(path, timeout: float = STATVFS_SECONDS) -> dict | None:
    """os.statvfs in a child, or None when it doesn't answer in time (a frozen volume) or
    fails. Returns bytes and inodes: size, used, free (for the unprivileged), files, ffree."""
    def run():
        s = os.statvfs(path)
        return {"size": s.f_blocks * s.f_frsize, "used": (s.f_blocks - s.f_bfree) * s.f_frsize,
                "avail": s.f_bavail * s.f_frsize, "files": s.f_files, "ffree": s.f_ffree}
    try:
        return in_child(run, timeout, confine=close_fds)
    except DataFsError:
        return None


def pct(used: int, total: int) -> float:
    return used * 100 / total if total else 0.0


def use(s: dict) -> tuple[float, float]:
    """(blocks %, inodes %) of a statvfs() answer."""
    return pct(s["used"], s["size"]), pct(s["files"] - s["ffree"], s["files"])


# ------------------------------------------------------------------ confinement (in the child)

def _prctl(option: int, arg: int) -> None:
    if _LIBC.prctl(option, ctypes.c_ulong(arg), ctypes.c_ulong(0), ctypes.c_ulong(0),
                   ctypes.c_ulong(0)) != 0:
        raise DataFsError("prctl failed")


def close_fds(w: int) -> None:
    """Close every fd but the answer pipe w; stdin, stdout and stderr go to /dev/null. A child
    stuck on a frozen volume then holds none of the parent's locks (the warning's flock, the
    data lock, the store), so it can't block later ticks or reads."""
    null = os.open("/dev/null", os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    top = max(w, null) + 1
    try:
        limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    except (OSError, ValueError):
        limit = 1 << 16
    os.closerange(3, w)
    os.closerange(w + 1, max(top, min(limit, 1 << 20)))


def _confine(root: str, uid: int, dev: int | None, keep: dict):
    """What the child does before it reads anything the app made (the module docstring's
    steps 1–3). The mount fd is opened as root (its parent directory is root-only) and kept
    in keep["fd"]."""
    def confine(w: int) -> None:
        close_fds(w)
        fd = os.open(root, DIR_FLAGS)
        if dev is not None and os.fstat(fd).st_dev != dev:
            raise DataFsError("the mount point is not the data volume")
        _prctl(PR_SET_DUMPABLE, 0)
        _prctl(PR_SET_NO_NEW_PRIVS, 1)
        for res, v in ((resource.RLIMIT_NOFILE, MAX_NEST + 32), (resource.RLIMIT_CORE, 0),
                       (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CPU, SECONDS + SLACK),
                       (resource.RLIMIT_AS, 1 << 30)):
            resource.setrlimit(res, (v, v))
        if os.geteuid() == 0:
            os.setgroups([])
            os.setresgid(uid, uid, uid)
            os.setresuid(uid, uid, uid)
            if os.getresuid() != (uid, uid, uid) or os.getgroups():
                raise DataFsError("could not give up root")
            # A uid change resets dumpability to fs.suid_dumpable: set it again.
            _prctl(PR_SET_DUMPABLE, 0)
        keep["fd"] = fd
    return confine


def openat2(dirfd: int, name: str) -> int:
    """Open a directory below dirfd without leaving it: no symlink anywhere on the way, no
    magic link, no other mount, nothing above dirfd. ENOSYS (an old kernel) is a refusal:
    there is no safe fallback."""
    how = _OpenHow(DIR_FLAGS, 0, RESOLVE)
    fd = _LIBC.syscall(ctypes.c_long(SYS_OPENAT2), ctypes.c_int(dirfd),
                       ctypes.c_char_p(os.fsencode(name)), ctypes.byref(how),
                       ctypes.c_size_t(ctypes.sizeof(how)))
    if fd < 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))
    return fd


def _resolve(fd: int, parts: list[str]) -> int:
    """The asked directory as an fd, with the refusal a box can act on."""
    try:
        return openat2(fd, "/".join(parts) or ".")
    except OSError as e:
        if e.errno == errno.ENOSYS:
            raise DataFsError("this host's kernel has no openat2 (Linux 5.6 or later): "
                              "huta data can't read the volume safely here; ask the operator")
        if e.errno == errno.ENOENT:
            raise DataFsError("no such directory")
        if e.errno == errno.ENOTDIR:
            raise DataFsError("not a directory")
        if e.errno == errno.ELOOP:
            raise DataFsError("the directory is or passes through a symlink; refused")
        if e.errno == errno.EXDEV:
            raise DataFsError("the directory leaves the data volume; refused")
        if e.errno == errno.EACCES:
            raise DataFsError("the app's user can't read that directory")
        raise DataFsError(f"can't open the directory ({errno.errorcode.get(e.errno, 'error')})")


def _show(name: str) -> str:
    """A name the child sends: bytes that aren't UTF-8 become \\xNN (the parent escapes
    control and format characters before anything is shown)."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


TYPES = ((stat.S_ISDIR, "d"), (stat.S_ISREG, "f"), (stat.S_ISLNK, "l"), (stat.S_ISFIFO, "p"),
         (stat.S_ISSOCK, "s"), (stat.S_ISCHR, "c"), (stat.S_ISBLK, "b"))


def _kind(mode: int) -> str:
    return next((k for f, k in TYPES if f(mode)), "?")


# ------------------------------------------------------------------ du and ls

class _Budget:
    def __init__(self, entries: int, seconds: float):
        self.left, self.end, self.cut = entries, time.monotonic() + seconds, ""

    def take(self) -> bool:
        if self.cut:
            return False
        self.left -= 1
        if self.left < 0:
            self.cut = "entries"
        elif time.monotonic() > self.end:
            self.cut = "time"
        return not self.cut


def _du(root: int, parts: list[str], depth: int, files: bool, budget: _Budget) -> dict:
    """Directories below the asked one to `depth`, each with allocated bytes (st_blocks * 512),
    apparent bytes and the number of entries that aren't directories, for its whole subtree.
    A file with several hard links is counted once, by (dev, ino)."""
    top = _resolve(root, parts)
    dev = os.fstat(top).st_dev
    seen: set[tuple[int, int]] = set()
    dirs: dict[tuple, list[int]] = {}        # path parts below the asked dir → [alloc, apparent, files]
    big: list = []                            # (alloc, n, path) heap of the largest files
    counted = {"entries": 0, "links": 0, "unreadable": 0, "deep": 0, "other_fs": 0, "n": 0}
    st0 = os.fstat(top)
    dirs[()] = [st0.st_blocks * 512, st0.st_size, 0]

    def add(path: tuple, alloc: int, size: int, is_file: bool) -> None:
        """Count an entry in the directory `path` (a file's parent, or a directory itself)
        and in each directory above it, down to `depth`."""
        for k in range(min(len(path), depth) + 1):
            rec = dirs.setdefault(path[:k], [0, 0, 0])
            rec[0] += alloc
            rec[1] += size
            rec[2] += is_file

    # Depth first, each directory opened only when its turn comes (from its parent's fd,
    # with openat2): the fds open at once are about the depth, not the width, of the tree.
    open_fds = {top}
    pending: dict[int, int] = {}              # a parent's fd → its children not yet opened
    stack: list = [(None, "", ())]
    try:
        while stack and not budget.cut:
            parent, name, path = stack.pop()
            if parent is None:
                fd = top
            else:
                try:
                    fd = openat2(parent, name)
                    open_fds.add(fd)
                except OSError:
                    fd = None
                    counted["unreadable"] += 1
                pending[parent] -= 1
                if not pending[parent]:
                    os.close(parent)
                    open_fds.discard(parent)
                    del pending[parent]
                if fd is None:
                    continue
            pending[fd] = 0
            try:
                with os.scandir(fd) as it:
                    for e in it:
                        if not budget.take():
                            break
                        if not path and not parts and e.name in SKIP_TOP:
                            continue
                        try:
                            s = e.stat(follow_symlinks=False)
                        except OSError:
                            counted["unreadable"] += 1
                            continue
                        counted["entries"] += 1
                        child = (*path, _show(e.name))
                        if stat.S_ISDIR(s.st_mode):
                            if s.st_dev != dev:
                                counted["other_fs"] += 1
                            elif len(child) > MAX_NEST:
                                counted["deep"] += 1
                            else:
                                add(child, s.st_blocks * 512, s.st_size, False)
                                stack.append((fd, e.name, child))
                                pending[fd] += 1
                            continue
                        if s.st_nlink > 1:
                            if (s.st_dev, s.st_ino) in seen:
                                counted["links"] += 1
                                continue
                            seen.add((s.st_dev, s.st_ino))
                        alloc = s.st_blocks * 512
                        add(path, alloc, s.st_size, True)
                        if files:
                            counted["n"] += 1
                            item = (alloc, counted["n"], "/".join(child), s.st_size,
                                    _kind(s.st_mode))
                            if len(big) < DU_FILES:
                                heapq.heappush(big, item)
                            elif item[0] > big[0][0]:
                                heapq.heapreplace(big, item)
            except OSError:
                counted["unreadable"] += 1
            if not pending[fd]:
                del pending[fd]
                os.close(fd)
                open_fds.discard(fd)
    finally:
        for fd in open_fds:
            os.close(fd)
    total = dirs.pop(())
    rows = sorted(([("/".join(p), *v) for p, v in dirs.items()]), key=lambda x: (-x[1], x[0]))
    return {"total": total, "dirs": rows[:DU_DIRS], "dir_count": len(rows),
            "files": [[p, a, sz, k] for a, _n, p, sz, k in sorted(big, reverse=True)],
            "links": counted["links"], "unreadable": counted["unreadable"],
            "deep": counted["deep"], "other_fs": counted["other_fs"],
            "entries": counted["entries"], "cut": budget.cut}


def _ls(root: int, parts: list[str], budget: _Budget) -> dict:
    """One directory's entries, largest first (allocated bytes; a directory counts its own
    blocks only: du gives subtree sizes)."""
    fd = _resolve(root, parts)
    rows, unreadable, n = [], 0, 0
    try:
        for e in os.scandir(fd):
            if not budget.take():
                break
            if not parts and e.name in SKIP_TOP:
                continue
            try:
                s = e.stat(follow_symlinks=False)
            except OSError:
                unreadable += 1
                continue
            n += 1
            item = (s.st_blocks * 512, n, _kind(s.st_mode), int(s.st_mtime), _show(e.name), s.st_size)
            if len(rows) < LS_MAX:
                heapq.heappush(rows, item)
            elif item[0] > rows[0][0]:
                heapq.heapreplace(rows, item)
    finally:
        os.close(fd)
    out = [[k, a, m, name, sz] for a, _n, k, m, name, sz in sorted(rows, key=lambda x: (-x[0], x[4]))]
    return {"entries": n, "rows": out, "unreadable": unreadable, "cut": budget.cut}


def walk(root, action: str, rel: str = "", depth: int = 2, files: bool = False,
         uid: int | None = None, dev: int | None = None, entries: int = ENTRIES,
         seconds: float = SECONDS) -> dict:
    """du or ls of `rel` below the mount point `root`, in a confined child (module
    docstring). uid: the project's, given up to when this process is root. dev: the st_dev the
    mount fd must have (the loop device), None to skip that check (tests). Raises
    DataFsError: a refusal to show as it is, or "timeout"."""
    parts = check_rel(rel)
    if action not in ("du", "ls"):
        raise DataFsError(f"unknown data action {action!r}")
    if os.geteuid() == 0 and uid is None:
        raise DataFsError("no project uid to read the volume as")
    keep: dict = {}

    def run():
        budget = _Budget(entries, seconds)
        t0 = time.monotonic()
        if action == "du":
            ans = _du(keep["fd"], parts, depth, files, budget)
        else:
            ans = _ls(keep["fd"], parts, budget)
        ans["seconds"] = round(time.monotonic() - t0, 2)
        return ans
    return in_child(run, seconds + SLACK, confine=_confine(str(root), uid if uid is not None else -1,
                                                           dev, keep))
