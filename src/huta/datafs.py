"""Reading a target's data volume for a dev box (docs/PLAN-data-files.md, D1): `statvfs` with a
deadline, and the confined walker behind `huta data du|ls`. D2 adds the confined deleter behind
`huta data rm|prune` (clean() below: the same child, the same confinement). D3 reuses both for
deletes the owner approves: manifest() lists exactly what a request covers, copy_aside() copies
those entries out of the volume into huta's undo tree, delete_exact() unlinks only entries that
still match the manifest and have their copy, and put_back() is the operator's undo.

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
(or, for rm and prune, remove) no more than the app itself could, and never leaves the volume. The child answers one JSON
object over the pipe; the parent kills it at the deadline.

The parent runs as root on the host. In the tests it runs as an ordinary user: there is no
uid to give up then (the drop is done only when the process is root), and everything else is
the same code.
"""

from __future__ import annotations

import ctypes
import errno
import fnmatch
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
CLEAN_ENTRIES = 500_000    # removals one rm/prune makes (D2)
CLEAN_SECONDS = 120        # and the time it may take (the operator's); then "run it again"
BOX_CLEAN_SECONDS = 20     # a box's call: it runs inside the serial pull intake
LIST_MAX = 1_000_000       # names one call lists (memory), kept ones included
PATH_MAX_BYTES, NAME_MAX_BYTES = 1024, 255
SKIP_TOP = ("lost+found",)

# openat2(2): struct open_how and the RESOLVE_* flags (linux/openat2.h). The syscall number is
# 437 on every architecture huta runs on (x86_64, aarch64).
SYS_OPENAT2 = 437
RESOLVE_NO_XDEV, RESOLVE_NO_MAGICLINKS, RESOLVE_NO_SYMLINKS, RESOLVE_BENEATH = 0x01, 0x02, 0x04, 0x08
RESOLVE = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
PR_SET_DUMPABLE, PR_SET_NO_NEW_PRIVS, PR_SET_PDEATHSIG = 4, 38, 1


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

_KILLED: set[int] = set()        # children killed at their deadline and not reaped yet
_KILLED_LOCK = threading.Lock()


def _reap(pid: int) -> None:
    """Collect a killed child. One stuck in a frozen filesystem dies only when it thaws: a
    daemon thread waits for it, so no zombie is left behind and nothing here blocks. Until it
    is reaped its pid stays in _KILLED (children_gone)."""
    try:
        if os.waitpid(pid, os.WNOHANG)[0]:
            return
    except ChildProcessError:
        return
    with _KILLED_LOCK:
        _KILLED.add(pid)

    def wait():
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        with _KILLED_LOCK:
            _KILLED.discard(pid)
    threading.Thread(target=wait, daemon=True, name="huta-datafs-reap").start()


def children_gone(timeout: float = 60) -> bool:
    """Every child this process killed at a deadline has ended (reaped), waiting up to
    timeout seconds. A caller that stopped the writers must not start them again while a
    killed child may still be writing or deleting on the volume (D3 undo, the delete unit)."""
    end = time.monotonic() + timeout
    while True:
        with _KILLED_LOCK:
            if not _KILLED:
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)


def _die_with_parent(parent: int) -> None:
    """In the child, after the uid drop (a credential change clears the parent-death signal):
    SIGKILL when the parent dies, and leave now if it already has (then nobody holds the locks
    this child works under)."""
    if _LIBC.prctl(PR_SET_PDEATHSIG, ctypes.c_ulong(signal.SIGKILL), ctypes.c_ulong(0),
                   ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
        os._exit(3)
    if os.getppid() != parent:
        os._exit(3)


def in_child(fn, timeout: float, confine=None, max_answer: int = ANSWER_MAX) -> dict:
    """Run fn() in a forked child; its dict comes back as JSON over a pipe. None-free: a
    child that dies, answers garbage or misses the deadline is a DataFsError. confine(w) runs
    first in the child (closing fds, giving up rights) and gets the pipe's write end.
    max_answer: the bytes of JSON it may send (a D3 manifest is larger than a du)."""
    r, w = os.pipe()
    parent = os.getpid()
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
            _die_with_parent(parent)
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
            elif len(buf) + len(chunk) > max_answer:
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


def _confine(root: str, uid: int, dev: int | None, keep: dict, cpu: int = SECONDS + SLACK,
              other: str | None = None, write: bool = False):
    """What the child does before it reads anything the app made (the module docstring's
    steps 1–3). The mount fd is opened as root (its parent directory is root-only) and kept
    in keep["fd"]. cpu: the CPU seconds it may use (a delete's budget is longer than a walk's).
    other (D3): a directory of huta's undo tree, opened as root too and kept in keep["dst"]; its
    parents are root-only, so the child reaches it only through that fd, and writes in it as
    the project's uid (the directory is the project's). write: lift the no-file-writes limit
    (copy_aside and put_back write files; everything else only reads or unlinks)."""
    def confine(w: int) -> None:
        close_fds(w)
        fd = os.open(root, DIR_FLAGS)
        if dev is not None and os.fstat(fd).st_dev != dev:
            raise DataFsError("the mount point is not the data volume")
        dst = os.open(other, DIR_FLAGS) if other is not None else None
        _prctl(PR_SET_DUMPABLE, 0)
        _prctl(PR_SET_NO_NEW_PRIVS, 1)
        fsize = resource.getrlimit(resource.RLIMIT_FSIZE)[1] if write else 0
        for res, v in ((resource.RLIMIT_NOFILE, MAX_NEST + 32), (resource.RLIMIT_CORE, 0),
                       (resource.RLIMIT_FSIZE, fsize), (resource.RLIMIT_CPU, cpu),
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
        if dst is not None:
            keep["dst"] = dst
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


def _du(root: int, parts: list[str], depth: int, files: bool, budget: _Budget,
        marks: list[tuple] = ()) -> dict:
    """Directories below the asked one to `depth`, each with allocated bytes (st_blocks * 512),
    apparent bytes and the number of entries that aren't directories, for its whole subtree.
    A file with several hard links is counted once, by (dev, ino). marks: directories (parts
    below the asked one; () is the asked one itself) whose whole subtrees are summed apart, at
    any depth: the live release's cleanable directories (D2)."""
    top = _resolve(root, parts)
    dev = os.fstat(top).st_dev
    seen: set[tuple[int, int]] = set()
    dirs: dict[tuple, list[int]] = {}        # path parts below the asked dir → [alloc, apparent, files]
    big: list = []                            # (alloc, n, path) heap of the largest files
    counted = {"entries": 0, "links": 0, "unreadable": 0, "deep": 0, "other_fs": 0, "n": 0}
    st0 = os.fstat(top)
    dirs[()] = [st0.st_blocks * 512, st0.st_size, 0]

    marked = [0, 0]                            # allocated bytes and files in `marks`

    def add(path: tuple, alloc: int, size: int, is_file: bool) -> None:
        """Count an entry in the directory `path` (a file's parent, or a directory itself)
        and in each directory above it, down to `depth`."""
        if marks and any(path[:len(m)] == m for m in marks):
            marked[0] += alloc
            marked[1] += is_file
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
            "marked": marked,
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
         seconds: float = SECONDS, marks: list[tuple] = ()) -> dict:
    """du or ls of `rel` below the mount point `root`, in a confined child (module
    docstring). uid: the project's, given up to when this process is root. dev: the st_dev the
    mount fd must have (the loop device), None to skip that check (tests). marks: du only,
    directories below `rel` summed apart (_du). Raises DataFsError: a refusal to show as it
    is, or "timeout"."""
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
            ans = _du(keep["fd"], parts, depth, files, budget, [tuple(m) for m in marks])
        else:
            ans = _ls(keep["fd"], parts, budget)
        ans["seconds"] = round(time.monotonic() - t0, 2)
        return ans
    return in_child(run, seconds + SLACK, confine=_confine(str(root), uid if uid is not None else -1,
                                                           dev, keep))


# ------------------------------------------------------------------ rm and prune (D2)

def _kind_of(e: OSError) -> str:
    """An errno as a word a box can act on (no path, no host text)."""
    return {errno.EACCES: "permission", errno.EPERM: "permission", errno.EROFS: "read-only",
            errno.EBUSY: "busy", errno.EISDIR: "changed", errno.ENOTDIR: "changed",
            errno.ELOOP: "symlink", errno.EXDEV: "other filesystem",
            errno.ENOTEMPTY: "not empty"}.get(e.errno, errno.errorcode.get(e.errno, "error"))


class _Moved(Exception):
    """A directory on the way down is no longer linked where it was opened (the app renamed
    it, maybe out of the cleanable directory): its subtree is left alone. level: its index in
    _Clean.chain."""

    def __init__(self, level: int):
        super().__init__(level)
        self.level = level


class _Clean:
    """One rm or prune in the child: what it removed (or, dry, would remove) and what it
    couldn't. The entries budget counts removals (and an entry kept by prune costs nothing
    but time), so a run that is cut has removed something and the next one goes on; the
    names a call lists are capped by LIST_MAX for memory."""

    def __init__(self, mode: str, dev: int, dry: bool, cutoff: float | None, glob: str | None,
                 budget: _Budget):
        self.mode, self.dev, self.dry, self.cutoff, self.glob = mode, dev, dry, cutoff, glob
        self.budget = budget
        self.listed = 0
        self.files = self.dirs = self.bytes = self.links = self.missing = 0
        self.errors: dict[str, int] = {}
        self.nlinks: dict[tuple[int, int], list[int]] = {}   # dry: (dev, ino) → [nlink, removed]
        # The directories opened below the base, top down: (parent fd, name, (dev, ino)).
        self.chain: list[tuple[int, str, tuple[int, int]]] = []

    def err(self, kind: str) -> None:
        self.errors[kind] = self.errors.get(kind, 0) + 1

    def timed_out(self) -> bool:
        if not self.budget.cut and time.monotonic() > self.budget.end:
            self.budget.cut = "time"
        return self.budget.cut == "time"

    def linked(self) -> None:
        """Before a removal in the innermost open directory: every directory opened below the
        base is still linked under its name in its parent, from the top down (fstatat, no
        symlink followed). A rename out of the cleanable directory raises _Moved for the
        first level that moved. What is left is the instant between this check and the
        unlink: the app must not move directories out of a cleanable directory."""
        for level, (pfd, name, ident) in enumerate(self.chain):
            try:
                s = os.stat(name, dir_fd=pfd, follow_symlinks=False)
            except OSError:
                raise _Moved(level) from None
            if (s.st_dev, s.st_ino) != ident or not stat.S_ISDIR(s.st_mode):
                raise _Moved(level)

    def take(self) -> bool:
        """One removal from the entries budget."""
        if self.budget.cut:
            return False
        self.budget.left -= 1
        if self.budget.left < 0:
            self.budget.cut = "entries"
            return False
        return not self.timed_out()

    def _gone(self, s: os.stat_result) -> None:
        """Count an entry that isn't a directory as unlinked. Its blocks count as freed only
        when it was the last name of its inode; a file with other hard links keeps them."""
        self.files += 1
        if s.st_nlink <= 1:
            self.bytes += s.st_blocks * 512
        elif not self.dry:
            self.links += 1
        else:
            rec = self.nlinks.setdefault((s.st_dev, s.st_ino), [s.st_nlink, 0])
            rec[1] += 1
            if rec[1] == rec[0]:
                self.bytes += s.st_blocks * 512

    def wanted(self, name: str, s: os.stat_result) -> bool:
        """prune: a regular file or symlink older than the cutoff, matching --name. rm: all."""
        if self.mode == "rm":
            return True
        if not (stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode)):
            return False
        if s.st_mtime >= self.cutoff:
            return False
        return self.glob is None or fnmatch.fnmatchcase(name, self.glob)

    def opendir(self, pfd: int, name: str, s: os.stat_result | None) -> int:
        """Open the directory `name` in pfd (openat2: no symlink, no other mount), check it is
        the inode lstat saw, and push it on the chain. Raises OSError."""
        fd = openat2(pfd, name)
        now = os.fstat(fd)
        if s is not None and (now.st_dev, now.st_ino) != (s.st_dev, s.st_ino):
            os.close(fd)
            raise OSError(errno.ENOTDIR, "changed")
        self.chain.append((pfd, name, (now.st_dev, now.st_ino)))
        return fd

    def closedir(self, fd: int) -> None:
        self.chain.pop()
        os.close(fd)

    def entry(self, pfd: int, name: str, s: os.stat_result | None, depth: int) -> bool:
        """Remove `name` in the directory pfd (a directory: its content first). True when it
        is gone (or would be, dry). Never follows a symlink: the entry is lstat'ed, a
        directory is opened with openat2 and must still be the inode lstat saw."""
        if s is None:
            try:
                s = os.stat(name, dir_fd=pfd, follow_symlinks=False)
            except FileNotFoundError:
                self.missing += 1
                return True
            except OSError as e:
                self.err(_kind_of(e))
                return False
        if stat.S_ISDIR(s.st_mode):
            if s.st_dev != self.dev:
                self.err("other filesystem")
                return False
            if depth >= MAX_NEST:
                self.err("nested too deep")
                return False
            try:
                fd = self.opendir(pfd, name, s)
            except FileNotFoundError:
                return True
            except OSError as e:
                self.err(_kind_of(e))
                return False
            level = len(self.chain) - 1
            try:
                left = self.empty(fd, depth + 1, top=False)
            except _Moved as m:
                if m.level != level:
                    raise
                self.err("moved")
                return False
            finally:
                self.closedir(fd)
            if left:
                return False
            if not self.take():
                return False
            if not self.dry:
                self.linked()
                try:
                    os.rmdir(name, dir_fd=pfd)
                except FileNotFoundError:
                    return True
                except OSError as e:
                    if not (self.mode == "prune" and e.errno in (errno.ENOTEMPTY, errno.EEXIST)):
                        self.err(_kind_of(e))     # rm: something appeared meanwhile
                    return False
            self.dirs += 1
            self.bytes += s.st_blocks * 512
            return True
        if not self.wanted(name, s):
            return False
        if not self.take():
            return False
        if not self.dry:
            self.linked()
            try:
                os.unlink(name, dir_fd=pfd)
            except FileNotFoundError:
                return True                        # gone already (the app, or a cut run)
            except OSError as e:
                self.err(_kind_of(e))
                return False
        self._gone(s)
        return True

    def empty(self, fd: int, depth: int, top: bool) -> int:
        """Remove what the directory fd holds (prune: what matches, and directories that end
        up empty). Returns how many entries are left (or would be). The names are read first
        and the listing closed, so one fd per level is open, never more."""
        if self.budget.cut:
            return 1
        names, left = [], 0
        try:
            with os.scandir(fd) as it:
                for e in it:
                    self.listed += 1
                    if self.listed > LIST_MAX:
                        self.budget.cut = self.budget.cut or "entries"
                    if self.budget.cut or self.timed_out():
                        left += 1
                        break
                    if top and e.name in SKIP_TOP:
                        left += 1
                        continue
                    try:
                        names.append((e.name, e.stat(follow_symlinks=False)))
                    except FileNotFoundError:
                        continue
                    except OSError as err:
                        self.err(_kind_of(err))
                        left += 1
        except OSError as err:
            self.err(_kind_of(err))
            return 1
        for i, (name, s) in enumerate(names):
            if self.budget.cut:
                return left + len(names) - i
            if not self.entry(fd, name, s, depth):
                left += 1
        return left


def _open_dir(fd: int, parts) -> int | str:
    """A directory below fd as an fd, or the word for why not."""
    try:
        return openat2(fd, "/".join(parts) or ".")
    except OSError as e:
        if e.errno == errno.ENOSYS:
            raise DataFsError("this host's kernel has no openat2 (Linux 5.6 or later): "
                              "huta data can't touch the volume safely here; ask the operator")
        if e.errno == errno.ENOTDIR:
            return "not a directory"           # a file, or a symlink (never followed)
        return "missing" if e.errno == errno.ENOENT else _kind_of(e)


def _descend(bfd: int, parts: list[str], c: _Clean) -> list[int] | str:
    """Open parts below the base one level at a time, each on the chain (so a removal below
    checks they are still linked). Returns the fds top down, or the word for why not; on a
    refusal nothing stays open or on the chain."""
    fds: list[int] = []
    pfd = bfd
    for name in parts:
        try:
            fd = c.opendir(pfd, name, None)
        except OSError as e:
            for f in reversed(fds):
                c.closedir(f)
            if e.errno == errno.ENOSYS:
                raise DataFsError("this host's kernel has no openat2 (Linux 5.6 or later): "
                                  "huta data can't touch the volume safely here; ask the operator")
            if e.errno == errno.ENOTDIR:
                try:
                    if stat.S_ISLNK(os.stat(name, dir_fd=pfd, follow_symlinks=False).st_mode):
                        return "symlink"
                except OSError:
                    pass
                return "not a directory"
            return "missing" if e.errno == errno.ENOENT else _kind_of(e)
        fds.append(fd)
        pfd = fd
    return fds


def _vfs(fd: int) -> dict:
    s = os.fstatvfs(fd)
    return {"size": s.f_blocks * s.f_frsize, "used": (s.f_blocks - s.f_bfree) * s.f_frsize,
            "avail": s.f_bavail * s.f_frsize, "files": s.f_files, "ffree": s.f_ffree}


def _clean(mount: int, mode: str, items: list[dict], c: _Clean) -> None:
    """Each item: {"base": parts, "rel": parts}. The base (a cleanable directory, or the
    volume's top for the operator) is opened once, with openat2 from the mount fd, and kept;
    everything else is opened beneath it one level at a time. rm with an empty rel empties the
    base and keeps it; rm otherwise removes the entry rel names. prune empties what matches
    below base/rel and never removes that directory itself. lost+found at the top is never
    touched."""
    bases: dict[tuple, int | str] = {}

    def failed(word: str) -> None:
        if word == "missing":
            c.missing += 1                      # not there (a cleanable dir too): no error
        else:
            c.err(word)
    try:
        for it in items:
            if c.budget.cut:
                break
            base, rel = tuple(it["base"]), list(it["rel"])
            full = [*base, *rel]
            if full and full[0] in SKIP_TOP:
                c.err("lost+found is the filesystem's")
                continue
            if base not in bases:
                bases[base] = _open_dir(mount, base)
            bfd = bases[base]
            if isinstance(bfd, str):
                failed(bfd)
                continue
            top = not base
            down = rel[:-1] if mode == "rm" and rel else rel
            fds = _descend(bfd, down, c)
            if isinstance(fds, str):
                failed(fds)
                continue
            dfd = fds[-1] if fds else bfd
            try:
                if mode == "rm" and rel:
                    c.entry(dfd, rel[-1], None, len(full))
                else:
                    c.empty(dfd, len(full), top=top and not rel)
            except _Moved:
                c.err("moved")
            finally:
                for f in reversed(fds):
                    c.closedir(f)
    finally:
        for fd in bases.values():
            if isinstance(fd, int):
                os.close(fd)


def clean(root, mode: str, items: list[dict], older_than: int | None = None,
          glob: str | None = None, dry_run: bool = False, uid: int | None = None,
          dev: int | None = None, entries: int = CLEAN_ENTRIES,
          seconds: float = CLEAN_SECONDS) -> dict:
    """huta data rm|prune below the mount point `root`, in the confined child (module
    docstring), as the project's uid. items: see _clean; their parts are checked again here.
    older_than: prune's age in seconds (mtime). Unlinks with dir fds only (unlink/rmdir with
    dir_fd), never follows a symlink, stays on the volume's device, skips lost+found, and
    checks before each removal that the directories it went through are still linked where
    they were (_Clean.linked). entries: removals per call; seconds: its time. A cut leaves
    part removed: the same call goes on from there, since what is gone is simply not found
    again. Returns counts, bytes, errors by kind, the cut and statvfs before and after."""
    if mode not in ("rm", "prune"):
        raise DataFsError(f"unknown data action {mode!r}")
    if mode == "prune" and not older_than:
        raise DataFsError("prune needs an age")
    for it in items:
        check_rel("/".join(it["base"]))
        check_rel("/".join(it["rel"]))
    if os.geteuid() == 0 and uid is None:
        raise DataFsError("no project uid to work on the volume as")
    keep: dict = {}

    def run():
        budget = _Budget(entries, seconds)
        t0 = time.monotonic()
        mount = keep["fd"]
        before = _vfs(mount)
        c = _Clean(mode, os.fstat(mount).st_dev, dry_run,
                   time.time() - older_than if older_than else None, glob, budget)
        _clean(mount, mode, items, c)
        return {"files": c.files, "dirs": c.dirs, "bytes": c.bytes, "links": c.links,
                "missing": c.missing, "errors": c.errors, "cut": budget.cut,
                "before": before, "after": _vfs(mount),
                "seconds": round(time.monotonic() - t0, 2)}
    return in_child(run, seconds + SLACK,
                    confine=_confine(str(root), uid if uid is not None else -1, dev, keep,
                                     cpu=int(seconds) + SLACK))


# ------------------------------------------------------------------ deletes the owner approves (D3)
# A box's rm or prune outside the cleanable directories becomes a plan. manifest() lists what
# it covers, exactly (each entry's path, type, dev, ino, size and mtime_ns); after the owner's
# tap, with the writers stopped, copy_aside() copies every entry that still matches into huta's
# undo tree and delete_exact() unlinks only entries that still match and whose copy is there.
# put_back() is the operator's `huta data undo`. All four run in the confined child, as the
# project's uid: the copies are made and read with the app's own rights, through fds, and the
# undo tree's directory is the project's (its parents are root-only: the child reaches it only
# through the fd opened before the drop).

MANIFEST_ENTRIES = 20_000        # entries one approved delete may list; more: "narrow it"
MANIFEST_ANSWER = 64 << 20       # bytes of JSON a manifest walk may send back
COPY_SECONDS = 2 * 3600          # the copy aside (the unit's RuntimeMaxSec covers both)
DELETE_SECONDS = 1800
CHUNK = 1 << 20
TOO_MANY = (f"the request covers more than {MANIFEST_ENTRIES:,} entries".replace(",", " ")
            + "; narrow it (a deeper path, or prune with --older-than or --name)")


def entry_of(path: tuple | list, s: os.stat_result) -> dict:
    """One manifest entry: the exact relative path (names as the filesystem has them) and the
    identity the later steps compare."""
    return {"p": "/".join(path), "t": _kind(s.st_mode), "dev": s.st_dev, "ino": s.st_ino,
            "size": s.st_size, "mtime_ns": s.st_mtime_ns, "blocks": s.st_blocks,
            "mode": stat.S_IMODE(s.st_mode)}


def same(s: os.stat_result, e: dict) -> bool:
    """The entry is still what the manifest lists: type, dev and ino; for a file or symlink
    also size and mtime_ns (a directory's own size and mtime change as its content goes). The
    same inode rewritten with the same size and mtime would still match."""
    if _kind(s.st_mode) != e["t"] or s.st_dev != e["dev"] or s.st_ino != e["ino"]:
        return False
    return e["t"] == "d" or (s.st_size == e["size"] and s.st_mtime_ns == e["mtime_ns"])


class _Manifest:
    """What one rm or prune would remove: files and symlinks, then each directory after its
    content when everything in it is listed (so it would end up empty). A fifo, socket or
    device is never listed (counted as other), and keeps its directory."""

    def __init__(self, mode: str, dev: int, cutoff: float | None, glob: str | None,
                 cap: int, end: float):
        self.mode, self.dev, self.cutoff, self.glob, self.cap, self.end = \
            mode, dev, cutoff, glob, cap, end
        self.out: list[dict] = []
        self.missing = self.other = self.kept = self.other_fs = self.deep = 0
        self.errors: dict[str, int] = {}

    def err(self, kind: str) -> None:
        self.errors[kind] = self.errors.get(kind, 0) + 1

    def add(self, path, s) -> None:
        if len(self.out) >= self.cap:
            raise DataFsError(TOO_MANY)
        self.out.append(entry_of(path, s))

    def wanted(self, name: str, s: os.stat_result) -> bool:
        if self.mode == "rm":
            return True
        if s.st_mtime >= self.cutoff:
            return False
        return self.glob is None or fnmatch.fnmatchcase(name, self.glob)

    def walk(self, fd: int, path: tuple, depth: int) -> bool:
        """List what the directory fd holds. True when every entry in it is listed."""
        if time.monotonic() > self.end:
            raise DataFsError(f"the walk took longer than {SECONDS} s; narrow it (a deeper "
                              "path, or prune with --older-than or --name)")
        names, complete = [], True
        try:
            with os.scandir(fd) as it:
                for e in it:
                    if not path and e.name in SKIP_TOP:
                        complete = False
                        continue
                    try:
                        names.append((e.name, e.stat(follow_symlinks=False)))
                    except FileNotFoundError:
                        continue
                    except OSError as err:
                        self.err(_kind_of(err))
                        complete = False
        except OSError as err:
            self.err(_kind_of(err))
            return False
        for name, s in names:
            child = (*path, name)
            if stat.S_ISDIR(s.st_mode):
                if s.st_dev != self.dev:
                    self.other_fs += 1
                    complete = False
                    continue
                if depth >= MAX_NEST:
                    self.deep += 1
                    complete = False
                    continue
                try:
                    cfd = openat2(fd, name)
                except OSError as err:
                    self.err(_kind_of(err))
                    complete = False
                    continue
                try:
                    now = os.fstat(cfd)
                    if (now.st_dev, now.st_ino) != (s.st_dev, s.st_ino):
                        self.err("changed")
                        complete = False
                        continue
                    sub = self.walk(cfd, child, depth + 1)
                finally:
                    os.close(cfd)
                if sub:
                    self.add(child, s)
                else:
                    complete = False
            elif stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode):
                if self.wanted(name, s):
                    self.add(child, s)
                else:
                    self.kept += 1
                    complete = False
            else:
                self.other += 1
                complete = False
        return complete


def manifest(root, mode: str, rels: list[list[str]], older_than: int | None = None,
             glob: str | None = None, uid: int | None = None, dev: int | None = None,
             entries: int = MANIFEST_ENTRIES, seconds: float = SECONDS) -> dict:
    """What a box's rm (each rel removed whole) or prune (below the one rel: files and symlinks
    older than older_than seconds, matching glob, then directories left empty; never rel itself)
    would remove, as manifest entries in the order they go (a directory after its content).
    In the confined child, read-only. Raises DataFsError TOO_MANY above `entries`, and "narrow
    it" past `seconds`. Returns {"entries", "missing", "other", "kept", "other_fs", "deep",
    "errors", "seconds"}."""
    if mode not in ("rm", "prune"):
        raise DataFsError(f"unknown data action {mode!r}")
    if mode == "prune" and (not older_than or len(rels) != 1):
        raise DataFsError("prune needs one directory and an age")
    for parts in rels:
        check_rel("/".join(parts))
        if mode == "rm" and not parts:
            raise DataFsError("the top of the volume can't be removed")
    if os.geteuid() == 0 and uid is None:
        raise DataFsError("no project uid to read the volume as")
    keep: dict = {}

    def run():
        t0 = time.monotonic()
        mount = keep["fd"]
        m = _Manifest(mode, os.fstat(mount).st_dev,
                      time.time() - older_than if older_than else None, glob, entries,
                      t0 + seconds)
        for parts in rels:
            if parts and parts[0] in SKIP_TOP:
                m.err("lost+found is the filesystem's")
                continue
            if mode == "prune":
                fd = _open_dir(mount, parts)
                if isinstance(fd, str):
                    m.missing += fd == "missing"
                    if fd != "missing":
                        m.err(fd)
                    continue
                try:
                    m.walk(fd, tuple(parts), len(parts))
                finally:
                    os.close(fd)
                continue
            pfd = _open_dir(mount, parts[:-1])
            if isinstance(pfd, str):
                m.missing += pfd == "missing"
                if pfd != "missing":
                    m.err(pfd)
                continue
            try:
                try:
                    s = os.stat(parts[-1], dir_fd=pfd, follow_symlinks=False)
                except FileNotFoundError:
                    m.missing += 1
                    continue
                except OSError as err:
                    m.err(_kind_of(err))
                    continue
                if stat.S_ISDIR(s.st_mode):
                    if s.st_dev != m.dev:
                        m.other_fs += 1
                        continue
                    try:
                        cfd = openat2(pfd, parts[-1])
                    except OSError as err:
                        m.err(_kind_of(err))
                        continue
                    try:
                        now = os.fstat(cfd)
                        if (now.st_dev, now.st_ino) != (s.st_dev, s.st_ino):
                            m.err("changed")
                            continue
                        if m.walk(cfd, tuple(parts), len(parts)):
                            m.add(parts, s)
                    finally:
                        os.close(cfd)
                elif stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode):
                    m.add(parts, s)
                else:
                    m.other += 1
            finally:
                os.close(pfd)
        return {"entries": m.out, "missing": m.missing, "other": m.other, "kept": m.kept,
                "other_fs": m.other_fs, "deep": m.deep, "errors": m.errors,
                "seconds": round(time.monotonic() - t0, 2)}
    return in_child(run, seconds + SLACK,
                    confine=_confine(str(root), uid if uid is not None else -1, dev, keep),
                    max_answer=MANIFEST_ANSWER)


def _split(e: dict) -> tuple[str, str]:
    """(the parent's path, the name) of an entry."""
    parent, _, name = e["p"].rpartition("/")
    return parent, name


def _copy_bytes(src: int, out: int) -> None:
    while True:
        buf = os.read(src, CHUNK)
        if not buf:
            return
        view = memoryview(buf)
        while view:
            view = view[os.write(out, view):]


def _undo_dir(dfd: int, parent: str, made: set) -> int:
    """The entry's parent directory in the undo tree, made (0700) where missing; an fd. The
    tree is huta's (only this child writes it), still opened one name at a time with openat2."""
    cur = openat2(dfd, ".")
    path: tuple = ()
    try:
        for name in (parent.split("/") if parent else []):
            path = (*path, name)
            try:
                os.mkdir(name, 0o700, dir_fd=cur)
            except FileExistsError:
                pass
            nxt = openat2(cur, name)
            os.close(cur)
            cur = nxt
            made.add(path)
        return cur
    except BaseException:
        os.close(cur)
        raise


def _copy_one(mount: int, dfd: int, e: dict, made: set) -> str:
    """Copy one file or symlink of the manifest into the undo tree if it still matches:
    "copied", "changed", "missing", or an error word. A file is read through an fd opened with
    O_NOFOLLOW and checked again (fstat) before and after the copy; the copy is created with
    O_EXCL, given the entry's mtime and fsynced. A symlink is copied as a link."""
    parent, name = _split(e)
    try:
        pfd = openat2(mount, parent or ".")
    except FileNotFoundError:
        return "missing"
    except OSError as err:
        return _kind_of(err)
    try:
        try:
            s = os.stat(name, dir_fd=pfd, follow_symlinks=False)
        except FileNotFoundError:
            return "missing"
        if not same(s, e):
            return "changed"
        qfd = _undo_dir(dfd, parent, made)
        try:
            if e["t"] == "l":
                target = os.readlink(name, dir_fd=pfd)
                if not same(os.stat(name, dir_fd=pfd, follow_symlinks=False), e):
                    return "changed"
                os.symlink(target, name, dir_fd=qfd)
                return "copied"
            src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                          dir_fd=pfd)
            try:
                if not same(os.fstat(src), e):
                    return "changed"
                out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                              | os.O_CLOEXEC, 0o600, dir_fd=qfd)
                try:
                    _copy_bytes(src, out)
                    os.utime(out, ns=(e["mtime_ns"], e["mtime_ns"]))
                    os.fsync(out)
                finally:
                    os.close(out)
                if not same(os.fstat(src), e):          # written meanwhile: no copy, no delete
                    os.unlink(name, dir_fd=qfd)
                    return "changed"
            finally:
                os.close(src)
            return "copied"
        finally:
            os.close(qfd)
    except OSError as err:
        return _kind_of(err)
    finally:
        os.close(pfd)


def copy_aside(root, dst, entries: list[dict], uid: int | None = None, dev: int | None = None,
               seconds: float = COPY_SECONDS) -> dict:
    """Copy each file and symlink of the manifest that still matches into dst (the plan's undo
    tree, relative paths kept), as the project's uid, then fsync every directory written.
    Returns {"copied": [entry indexes], "changed", "missing", "errors"}. Raises DataFsError
    ("timeout" past seconds): then nothing may be deleted."""
    if os.geteuid() == 0 and uid is None:
        raise DataFsError("no project uid to copy as")
    keep: dict = {}

    def run():
        mount, dfd = keep["fd"], keep["dst"]
        end = time.monotonic() + seconds
        out = {"copied": [], "changed": 0, "missing": 0, "errors": {}}
        made: set = set()
        for i, e in enumerate(entries):
            if e["t"] == "d":
                continue
            if time.monotonic() > end:
                raise DataFsError("timeout")
            r = _copy_one(mount, dfd, e, made)
            if r == "copied":
                out["copied"].append(i)
            elif r in ("changed", "missing"):
                out[r] += 1
            else:
                out["errors"][r] = out["errors"].get(r, 0) + 1
        for path in sorted(made, key=len, reverse=True):
            fd = openat2(dfd, "/".join(path))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        os.fsync(dfd)
        return out
    return in_child(run, seconds + SLACK,
                    confine=_confine(str(root), uid if uid is not None else -1, dev, keep,
                                     cpu=int(seconds) + SLACK, other=str(dst), write=True))


def _has_copy(dfd: int, e: dict) -> bool:
    """The undo tree holds this entry's copy (same type; a file of the same size)."""
    parent, name = _split(e)
    try:
        q = openat2(dfd, parent or ".")
    except OSError:
        return False
    try:
        s = os.stat(name, dir_fd=q, follow_symlinks=False)
    except OSError:
        return False
    finally:
        os.close(q)
    return _kind(s.st_mode) == e["t"] and (e["t"] != "f" or s.st_size == e["size"])


def _unlink_one(c: _Clean, mount: int, dfd: int, e: dict) -> str:
    """Remove one manifest entry if it still matches and (a file or symlink) its copy is in
    the undo tree: "deleted", "changed", "missing", "no copy", "moved" or an error word. The
    directories above are opened one name at a time on c's chain and checked still linked
    just before the unlink (D2's ancestry check); a directory goes only when empty."""
    if e["t"] != "d" and not _has_copy(dfd, e):
        return "no copy"
    parent, name = _split(e)
    fds = _descend(mount, parent.split("/") if parent else [], c)
    if isinstance(fds, str):
        return fds
    pfd = fds[-1] if fds else mount
    try:
        try:
            s = os.stat(name, dir_fd=pfd, follow_symlinks=False)
        except FileNotFoundError:
            return "missing"
        if not same(s, e):
            return "changed"
        c.linked()
        if e["t"] == "d":
            os.rmdir(name, dir_fd=pfd)
        else:
            os.unlink(name, dir_fd=pfd)
            if s.st_nlink <= 1:
                c.bytes += s.st_blocks * 512
            else:
                c.links += 1
        return "deleted"
    except _Moved:
        return "moved"
    except FileNotFoundError:
        return "missing"
    except OSError as err:
        return _kind_of(err)
    finally:
        for f in reversed(fds):
            c.closedir(f)


def delete_exact(root, dst, entries: list[dict], copied: list[int], uid: int | None = None,
                 dev: int | None = None, seconds: float = DELETE_SECONDS) -> dict:
    """Unlink the manifest's files and symlinks that were copied aside and still match, then
    its directories (in manifest order: each after its content) that are still the same inode
    and now empty. Never anything the manifest doesn't list, never an entry without its copy.
    Returns {"deleted", "dirs", "bytes", "links", "changed", "missing", "skipped", "errors",
    "before", "after"}; skipped: entries never copied (changed or missing at the copy)."""
    if os.geteuid() == 0 and uid is None:
        raise DataFsError("no project uid to delete as")
    keep: dict = {}
    ok = set(copied)

    def run():
        mount, dfd = keep["fd"], keep["dst"]
        before = _vfs(mount)
        c = _Clean("rm", os.fstat(mount).st_dev, False, None, None,
                   _Budget(len(entries) + 1, seconds))
        out = {"deleted": 0, "dirs": 0, "changed": 0, "missing": 0, "skipped": 0, "errors": {}}
        order = [i for i, e in enumerate(entries) if e["t"] != "d"] + \
                [i for i, e in enumerate(entries) if e["t"] == "d"]
        end = time.monotonic() + seconds
        for i in order:
            e = entries[i]
            if e["t"] != "d" and i not in ok:
                out["skipped"] += 1
                continue
            if time.monotonic() > end:
                raise DataFsError("timeout")
            r = _unlink_one(c, mount, dfd, e)
            if r == "deleted":
                out["dirs" if e["t"] == "d" else "deleted"] += 1
            elif r in ("changed", "missing"):
                out[r] += 1
            elif not (e["t"] == "d" and r == "not empty"):
                out["errors"][r] = out["errors"].get(r, 0) + 1
        out.update(bytes=c.bytes, links=c.links, before=before, after=_vfs(mount))
        return out
    return in_child(run, seconds + SLACK,
                    confine=_confine(str(root), uid if uid is not None else -1, dev, keep,
                                     cpu=int(seconds) + SLACK, other=str(dst)))


def _vol_dir(mount: int, parent: str, modes: dict, made: list) -> int | str:
    """The entry's parent directory on the volume, made where missing (with the mode the
    manifest recorded, else 0755); an fd, or the word for why not."""
    cur = openat2(mount, ".")
    path = ""
    try:
        for name in (parent.split("/") if parent else []):
            path = f"{path}/{name}" if path else name
            try:
                nxt = openat2(cur, name)
            except FileNotFoundError:
                os.mkdir(name, 0o700, dir_fd=cur)
                nxt = openat2(cur, name)
                os.chmod(nxt, modes.get(path, 0o755) & 0o777)
                made.append(path)
            except OSError as err:
                os.close(cur)
                return "in the way" if err.errno in (errno.ENOTDIR, errno.ELOOP) else _kind_of(err)
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        os.close(cur)
        raise


USE_TMPFILE = True               # False: always the random-name fallback (tests)


def _tmp_file(q: int) -> tuple[int, str | None]:
    """A new file in the directory q that has no name yet: O_TMPFILE, then linked into place
    (_link_tmp). Where the filesystem lacks O_TMPFILE, a random name created with O_EXCL: it
    can't be a name the app made, and only this exact inode is ever unlinked by it. Returns
    (fd, the random name or None)."""
    if USE_TMPFILE:
        try:
            return os.open(".", os.O_TMPFILE | os.O_WRONLY | os.O_CLOEXEC, 0o600, dir_fd=q), None
        except OSError as err:
            if err.errno not in (errno.EOPNOTSUPP, errno.EISDIR, errno.EINVAL):
                raise
    name = f".huta-undo-{os.urandom(12).hex()}"
    return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                   0o600, dir_fd=q), name


def _drop_tmp(q: int, fd: int, tmp: str | None) -> None:
    """Remove the random-named temporary file, only if that name is still this inode."""
    if tmp is None:
        return
    try:
        mine, now = os.fstat(fd), os.stat(tmp, dir_fd=q, follow_symlinks=False)
    except OSError:
        return
    if (mine.st_dev, mine.st_ino) == (now.st_dev, now.st_ino):
        os.unlink(tmp, dir_fd=q)


def _link_tmp(q: int, fd: int, tmp: str | None, name: str) -> None:
    """Give the temporary file its name with linkat: never replaces (FileExistsError)."""
    if tmp is None:
        os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=q, follow_symlinks=True)
    else:
        os.link(tmp, name, src_dir_fd=q, dst_dir_fd=q, follow_symlinks=False)


def _put_one(mount: int, sfd: int, e: dict, modes: dict, made: list) -> str:
    """Put one file or symlink back from the undo tree where nothing has its name now:
    "restored", "exists", "no copy", "in the way" or an error word. A file is written with no
    name yet (O_TMPFILE, or a random O_EXCL name), given its mode (without setuid/setgid) and
    mtime, fsynced, then linked to its name with linkat, which never replaces anything. No
    name the app could have made is ever unlinked."""
    parent, name = _split(e)
    q = _vol_dir(mount, parent, modes, made)
    if isinstance(q, str):
        return q
    try:
        try:
            os.stat(name, dir_fd=q, follow_symlinks=False)
            return "exists"
        except FileNotFoundError:
            pass
        try:
            sp = openat2(sfd, parent or ".")
        except OSError:
            return "no copy"
        try:
            if e["t"] == "l":
                try:
                    target = os.readlink(name, dir_fd=sp)
                except OSError:
                    return "no copy"
                try:
                    os.symlink(target, name, dir_fd=q)
                except FileExistsError:
                    return "exists"
                return "restored"
            try:
                src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                              dir_fd=sp)
            except OSError:
                return "no copy"
            try:
                if not stat.S_ISREG(os.fstat(src).st_mode):
                    return "no copy"
                out, tmp = _tmp_file(q)
                try:
                    _copy_bytes(src, out)
                    os.chmod(out, e["mode"] & 0o777)
                    os.utime(out, ns=(e["mtime_ns"], e["mtime_ns"]))
                    os.fsync(out)
                    try:
                        _link_tmp(q, out, tmp, name)
                    except FileExistsError:
                        return "exists"
                finally:
                    _drop_tmp(q, out, tmp)
                    os.close(out)
            finally:
                os.close(src)
            os.fsync(q)
            return "restored"
        finally:
            os.close(sp)
    except OSError as err:
        return _kind_of(err)
    finally:
        os.close(q)


def put_back(root, src, entries: list[dict], copied: list[int],
             uid: int | None = None, dev: int | None = None,
             seconds: float = COPY_SECONDS) -> dict:
    """`huta data undo`: each copied entry back from the undo tree src to its path on the
    volume, where nothing exists under that name now; then the manifest's directories that are
    missing. As the project's uid, so what comes back is the app's. Returns {"restored",
    "dirs", "skipped": [[path, why]…] (the first 1000; files and directories), "skipped_n",
    "errors"}."""
    if os.geteuid() == 0 and uid is None:
        raise DataFsError("no project uid to restore as")
    keep: dict = {}

    def run():
        mount, sfd = keep["fd"], keep["dst"]
        modes = {e["p"]: e["mode"] for e in entries if e["t"] == "d"}
        made: list = []
        out = {"restored": 0, "skipped": [], "skipped_n": 0, "errors": {}}
        end = time.monotonic() + seconds
        def skip(path: str, why: str) -> None:
            out["skipped_n"] += 1
            if len(out["skipped"]) < 1000:
                out["skipped"].append([path, why])
        for i in sorted(copied):
            if time.monotonic() > end:
                raise DataFsError("timeout")
            e = entries[i]
            r = _put_one(mount, sfd, e, modes, made)
            if r == "restored":
                out["restored"] += 1
            else:
                skip(e["p"], r)
        for e in entries:
            if e["t"] == "d":
                try:
                    q = _vol_dir(mount, e["p"], modes, made)
                except OSError as err:
                    q = _kind_of(err)
                if isinstance(q, str):
                    # A directory that couldn't be made again is skipped like a file, so the
                    # answer and the recorded outcome say it.
                    skip(e["p"], q)
                else:
                    os.close(q)
        out["dirs"] = len(made)
        return out
    return in_child(run, seconds + SLACK,
                    confine=_confine(str(root), uid if uid is not None else -1, dev, keep,
                                     cpu=int(seconds) + SLACK, other=str(src), write=True))
