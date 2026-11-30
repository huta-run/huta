"""Reading a target's data volume for a dev box (docs/PLAN-data-files.md, D1): `statvfs` with a
deadline, and the confined walker behind `huta data du|ls`. D2 adds the confined deleter behind
`huta data rm|prune` (clean() below: the same child, the same confinement); D3 (planned) reuses
both.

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


def _confine(root: str, uid: int, dev: int | None, keep: dict, cpu: int = SECONDS + SLACK):
    """What the child does before it reads anything the app made (the module docstring's
    steps 1–3). The mount fd is opened as root (its parent directory is root-only) and kept
    in keep["fd"]. cpu: the CPU seconds it may use (a delete's budget is longer than a walk's)."""
    def confine(w: int) -> None:
        close_fds(w)
        fd = os.open(root, DIR_FLAGS)
        if dev is not None and os.fstat(fd).st_dev != dev:
            raise DataFsError("the mount point is not the data volume")
        _prctl(PR_SET_DUMPABLE, 0)
        _prctl(PR_SET_NO_NEW_PRIVS, 1)
        for res, v in ((resource.RLIMIT_NOFILE, MAX_NEST + 32), (resource.RLIMIT_CORE, 0),
                       (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CPU, cpu),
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
