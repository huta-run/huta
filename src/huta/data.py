"""Persistent data for a target (DESIGN-v1 §3): its own ext4 filesystem in a sparse image file,
loop-mounted by a generated systemd mount unit; consistent backups by freezing that filesystem.

Paths (root-only, under the state dir):
  <state>/data/<p>/<t>.img   the filesystem image
  <state>/data/<p>/<t>/      its mount point; the directory underneath is root 0000, so an
                             unmounted volume is unusable instead of silently on the root disk
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .cfg import ConfigError, Platform, Project, Target, assert_root_dir
from .runtime import data_paths

UNIT_DIR = Path("/etc/systemd/system")
MARK = "# managed-by: huta"
FREEZE_LIMIT = 60          # seconds the filesystem may stay frozen
THAW_GUARD = 90            # a transient timer thaws it even if huta dies while it is frozen


class DataError(Exception):
    pass


def _run(cmd: list[str], timeout: float = 300, check: bool = True, env=None,
         input_=None) -> subprocess.CompletedProcess:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd="/",
                           env=env, input=input_)
    except subprocess.TimeoutExpired:
        raise DataError(f"{cmd[0]}: no result after {int(timeout)} s")
    if check and r.returncode != 0:
        raise DataError(f"{' '.join(cmd[:2])}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


def unit_name(where: Path) -> str:
    return _run(["systemd-escape", "--path", "--suffix=mount", str(where)]).stdout.strip()


def _unescape(field: str) -> str:
    """A mountinfo path: space, tab, newline and backslash are written as \\ooo."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def mounted(where: Path) -> bool:
    """Whether something is mounted at `where`, from /proc/self/mountinfo: no lookup on the
    mounted filesystem, so a stuck or frozen volume can't hang the caller (status, the data
    warning) before its read gets a deadline."""
    want = os.path.abspath(where)
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
            return any(len(x := line.split(" ")) > 4 and _unescape(x[4]) == want for line in f)
    except OSError:
        return os.path.ismount(where)


def loop_device(where: Path) -> str:
    dev = _run(["findmnt", "-n", "-o", "SOURCE", "--mountpoint", str(where)]).stdout.strip()
    if not re.fullmatch(r"/dev/loop\d+", dev):
        raise DataError(f"{where} is not a loop mount ({dev or 'nothing'})")
    return dev


def ensure(platform: Platform, project: Project, t: Target) -> str:
    """Create, mount and grow the volume to the size that counts (size_bytes: the registry's
    data.size, or a size the owner approved with huta data grow). Idempotent."""
    if not t.data:
        raise DataError(f"{project.name}/{t.name} has no data in the host registry")
    img, where = data_paths(platform, t)
    base = img.parent
    for d in (platform.state_dir / "data", base):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    assert_root_dir(base)
    want = size_bytes(platform, t)
    said = []
    if not mounted(where):
        where.mkdir(mode=0o000, exist_ok=True)
        os.chown(where, 0, 0)
        os.chmod(where, 0o000)
    # The room check and the change that commits the space (the image made, or grown to its
    # size) under the host-wide admission lock: two admissions on one disk can't both spend
    # the same room. The loop device and resize2fs come later, outside it.
    with admission(platform):
        _check_room(platform, want, img)
        if not img.exists():
            # Made under a temporary name and renamed when formatted: a crash can't leave an
            # unformatted image under the real name (codex code review #14).
            tmp = img.with_name(f".{img.name}.new")
            tmp.unlink(missing_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                os.ftruncate(fd, want)
            finally:
                os.close(fd)
            _run(["mkfs.ext4", "-q", "-F", "-m", "0", "-L", f"huta-{t.project}"[:16],
                  "-E", f"root_owner={project.uid}:{project.uid}", str(tmp)])
            os.rename(tmp, img)
            said.append(f"created a {size_text(want)} volume")
        elif want > img.stat().st_size:
            _grow_image(img, want)
            said.append(f"grown to {size_text(want)}")
    unit = unit_name(where)
    text = "\n".join([
        f"{MARK} — data of {t.project}/{t.name}. Do not edit; see /etc/huta/projects.d.",
        "[Unit]", f"Description=huta data {t.project}/{t.name}",
        "Before=docker.service",
        "[Mount]", f"What={img}", f"Where={where}", "Type=ext4",
        "Options=loop,nodev,nosuid,noexec,noatime",
        "[Install]", "WantedBy=multi-user.target", ""])
    path = UNIT_DIR / unit
    if not path.exists() or path.read_text() != text:
        if path.exists() and not path.read_text().startswith(MARK):
            raise DataError(f"{path} exists and is not managed by huta")
        _write(path, text)
        _run(["systemctl", "daemon-reload"])
    if not mounted(where):
        _run(["systemctl", "enable", "--now", unit])
        said.append("mounted")
    if not mounted(where):
        raise DataError(f"{where}: not mounted after starting {unit}")
    st = os.stat(where)
    if st.st_uid != project.uid or st.st_mode & 0o777 != 0o700:
        os.chown(where, project.uid, project.uid)
        os.chmod(where, 0o700)
    have = img.stat().st_size
    said += grow_steps(img, where, want)
    if want < have:
        said.append(f"registry says {t.data['size']}, volume is larger: shrinking is not done")
    g = grown(platform, t)
    if g is not None and t.data["bytes"] >= g["bytes"]:
        # The registry caught up with an approved growth: its record no longer matters.
        grow_file(platform, t).unlink(missing_ok=True)
    return ", ".join(said) or "volume ready"


def grow_steps(img: Path, where: Path, want: int) -> list[str]:
    """Grow (never shrink) a mounted volume online to `want` bytes: the image file, the loop
    device (losetup -c), the filesystem (resize2fs). Each step is checked against what is
    really there, so a growth interrupted half-way finishes on the next call. Shared by ensure
    and an approved huta data grow (datagrow.py)."""
    said = []
    if want > img.stat().st_size:
        _grow_image(img, want)
        said.append(f"grown to {size_text(want)}")
    dev = loop_device(where)
    if _dev_bytes(dev) < img.stat().st_size:
        _run(["losetup", "-c", dev])
    # At block granularity: anything the device has beyond one MiB more than ext4 is grown
    # into (resize2fs itself drops a last block group too small to hold its metadata).
    if _fs_bytes(dev) + (1 << 20) <= _dev_bytes(dev):
        _run(["resize2fs", dev], timeout=1800)
    return said


FS_SLACK = 16 << 20        # ext4 may end this much short of its device (a dropped last group)


def fs_size(where: Path) -> int:
    """The size of the mounted volume's ext4 filesystem (dumpe2fs of its loop device)."""
    return _fs_bytes(loop_device(where))


def _grow_image(img: Path, n: int) -> None:
    os.truncate(img, n)


def _dev_bytes(dev: str) -> int:
    return int(_run(["blockdev", "--getsize64", dev]).stdout.strip())


def _fs_bytes(dev: str) -> int:
    out = _run(["dumpe2fs", "-h", dev]).stdout
    b = re.search(r"^Block count:\s+(\d+)", out, re.M)
    z = re.search(r"^Block size:\s+(\d+)", out, re.M)
    if not b or not z:
        raise DataError(f"dumpe2fs -h {dev}: no block count or block size in its output")
    return int(b.group(1)) * int(z.group(1))


def size_text(n: int) -> str:
    """A size as the registry writes it: 12g, 1536m."""
    return f"{n >> 30}g" if n % (1 << 30) == 0 else f"{n >> 20}m"


def gib_text(n: int) -> str:
    """12 GiB, 1.5 GiB, 512 MiB."""
    if n < 1 << 30:
        return f"{n >> 20} MiB"
    return f"{n / (1 << 30):.1f}".rstrip("0").rstrip(".") + " GiB"


# ------------------------------------------------------------------ the size that counts

GROW_MAX_DEFAULT = 64 << 30
GROW_FILE_MAX = 4096


def grow_file(platform: Platform, t: Target) -> Path:
    """<state>/data/<p>/<t>.grow.json: the size the owner approved (docs/PLAN-data-grow.md)."""
    img, _where = data_paths(platform, t)
    return img.with_name(f"{t.name}.grow.json")


def grown(platform: Platform, t: Target) -> dict | None:
    """The approved growth record {"bytes", "plan", "at"}, or None (none, or unreadable)."""
    return _read_grow(grow_file(platform, t))


def _read_grow(path: Path) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        raw = os.read(fd, GROW_FILE_MAX + 1)
    finally:
        os.close(fd)
    try:
        d = json.loads(raw) if len(raw) <= GROW_FILE_MAX else None
    except ValueError:
        return None
    if not isinstance(d, dict) or type(d.get("bytes")) is not int or d["bytes"] <= 0:
        return None
    return d


def size_bytes(platform: Platform, t: Target) -> int:
    """The size that counts: max(the registry's data.size, the approved grow file). huta never
    rewrites the registry; a growth the owner approved lives in the grow file."""
    g = grown(platform, t)
    return max(t.data["bytes"], g["bytes"] if g else 0)


def write_grow(platform: Platform, t: Target, nbytes: int, pid: str) -> None:
    """Record an approved size, before the image changes: root 0600, written atomically
    (a temporary file, fsynced, renamed, the directory fsynced)."""
    p = grow_file(platform, t)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, (json.dumps({"bytes": nbytes, "plan": pid, "at": time.time()},
                                 sort_keys=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, p)
    dfd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def committed_size(platform: Platform, t: Target) -> int:
    """The volume's size as huta data grow sees it: the larger of its image (0 before it is
    made) and the size that counts. The request and the warning's figure use this one basis."""
    img, _where = data_paths(platform, t)
    try:
        have = img.stat().st_size
    except FileNotFoundError:
        have = 0
    return max(have, size_bytes(platform, t))


def grow_on(t: Target) -> bool:
    """Whether huta data grow may ask the owner (registry data.grow, default true)."""
    return bool((t.data or {}).get("grow", True))


def grow_max(t: Target) -> int:
    """The registry's data.grow_max (default 64 GiB)."""
    return int((t.data or {}).get("grow_max", GROW_MAX_DEFAULT))


GROW_HARD_MAX = 512 << 30      # = the registry's cap on data.size
GROW_MIN_STEP = 64 << 20       # a grow request adds at least this much


def grow_limit(t: Target) -> int:
    """The largest size huta data grow may ask for: data.grow_max, never above 512 GiB."""
    return min(grow_max(t), GROW_HARD_MAX)


# ------------------------------------------------------------------ admission

ADMISSION_WAIT = 120       # seconds an admission waits for another one on the host


@contextmanager
def admission(platform: Platform, wait: float | None = None):
    """The host-wide admission lock (<state>/locks/_host--_admission.lock): held from a room
    check until the commitment it admitted is durable (a volume's image made or truncated to
    its size, an approved growth's grow file written, a snapshot's scratch image made), so two
    admissions on one disk can't both spend the same room. Lock order: after the target lock
    and the data lock; never held across losetup or resize2fs. Short."""
    d = platform.state_dir / "locks"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(d / "_host--_admission.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                 | os.O_CLOEXEC, 0o600)
    try:
        end = time.monotonic() + (ADMISSION_WAIT if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise DataError("another volume or snapshot is being admitted on this host "
                                    "(the admission lock); try again in a minute")
                time.sleep(0.2)
        yield
    finally:
        os.close(fd)


# ------------------------------------------------------------------ room on the disk

class Room:
    """What one filesystem has: free bytes (f_bavail: ext4's 5 % for root is not counted), the
    host's reserve, and what every huta image on it may still allocate (sparse files)."""

    def __init__(self, path: Path, free: int, reserve: int, outstanding: int):
        self.path, self.free, self.reserve, self.outstanding = path, free, reserve, outstanding

    def need(self, more: int = 0) -> int:
        """Free bytes this disk must have for `more` new bytes of images."""
        return more + self.outstanding + self.reserve

    def low(self) -> bool:
        return self.free < self.reserve

    def over(self) -> bool:
        return self.free < self.outstanding + self.reserve


def _free(path: Path) -> int:
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize


def _images(platform: Platform) -> list[Path]:
    return [*(platform.state_dir / "data").glob("*/*.img"),
            *(platform.state_dir / "snapshots").glob("*/*/*/scratch.img")]


def room(platform: Platform, path: Path, exclude: Path | None = None) -> Room:
    """The room on the filesystem of `path`: every huta volume and snapshot scratch image on
    that same filesystem (by st_dev), each counted once (by dev and inode), except `exclude`.
    One rule for creating or growing a volume (_check_room, max_size), a snapshot's scratch
    (snapprep.room_check) and the host-disk warning (docs/PLAN-data-grow.md, R1)."""
    dev = os.stat(path).st_dev
    skip = None
    if exclude is not None:
        try:
            x = os.lstat(exclude)
            skip = (x.st_dev, x.st_ino)
        except OSError:
            pass
    seen = set()
    outstanding = 0
    for other in _images(platform):
        try:
            s = os.lstat(other)
        except OSError:
            continue
        if not stat.S_ISREG(s.st_mode) or s.st_dev != dev:
            continue
        key = (s.st_dev, s.st_ino)
        if key == skip or key in seen:
            continue
        seen.add(key)
        # A volume's commitment is its image's size or the size an approved growth recorded
        # (its grow file, written before the image grows), whichever is larger.
        size = s.st_size
        if other.suffix == ".img" and other.parent.parent.name == "data":
            g = _read_grow(other.with_name(f"{other.stem}.grow.json"))
            if g:
                size = max(size, g["bytes"])
        outstanding += max(0, size - s.st_blocks * 512)
    return Room(Path(path), _free(path), platform.disk_reserve, outstanding)


def room_text(r: Room, nbytes: int) -> str:
    return (f"{r.free >> 30} GiB free, {r.need(nbytes) >> 30} GiB needed (every volume full, "
            f"plus the {gib_text(r.reserve)} reserve)")


def growth_need(platform: Platform, want: int, img: Path) -> tuple[Room, int] | None:
    """(the room, the new bytes) for growing or creating `img` to `want`; None when it already
    is that large."""
    have = img.stat().st_size if img.exists() else 0
    if want <= have:
        return None
    used_now = (img.stat().st_blocks * 512) if img.exists() else 0
    return room(platform, img.parent, exclude=img), want - used_now


def _check_room(platform: Platform, want: int, img: Path) -> None:
    """Sparse images don't reserve space: refuse to create or grow one unless the disk could
    hold every huta image on it full, plus the reserve (design #17, code review #7;
    docs/PLAN-data-grow.md, R1)."""
    g = growth_need(platform, want, img)
    if g is None:
        return
    r, more = g
    if r.free < r.need(more):
        raise DataError(f"not enough disk for a {size_text(want)} volume: {room_text(r, more)}")


def max_size(platform: Platform, t: Target) -> int | None:
    """The largest size the volume could grow to today: _check_room's rule solved for the size
    (every other image on its disk full, plus the reserve). None when the image or its disk
    can't be read."""
    img, _where = data_paths(platform, t)
    try:
        used_now = img.stat().st_blocks * 512
        r = room(platform, img.parent, exclude=img)
        return max(0, r.free - r.outstanding - r.reserve + used_now)
    except OSError:
        return None


def disks(platform: Platform) -> list[Room]:
    """The filesystems the host-disk warning watches: the state dir's (the images), and the
    backup dir's when it is another one (the nearest existing parent before the first copy)."""
    out = []
    devs = set()
    paths = [platform.state_dir]
    if platform.backup:
        p = Path(platform.backup["dir"])
        while not p.exists() and p != p.parent:
            p = p.parent
        paths.append(p)
    for p in paths:
        try:
            dev = os.stat(p).st_dev
            if dev in devs:
                continue
            devs.add(dev)
            out.append(room(platform, p))
        except OSError:
            continue
    return out


def disk_text(r: Room) -> str | None:
    """The host-disk line for a filesystem in trouble (the warning, huta status), or None."""
    if r.low():
        return (f"🟥 host disk {r.path}: {gib_text(r.free)} free, under the "
                f"{gib_text(r.reserve)} reserve huta keeps for releases, logs and backups. Free "
                "space on this disk (docker image/builder prune, old logs); huta grows no "
                "volume until then.")
    if r.over():
        return (f"⚠️ host disk {r.path}: {gib_text(r.free)} free; huta's data volumes may still "
                f"grow into {gib_text(r.outstanding)} and the reserve is {gib_text(r.reserve)}. "
                "If they fill, every volume and the host run out of space together. Free space "
                "on this disk or move something off it.")
    return None


def disk_line(r: Room) -> str | None:
    """huta status's `disk` line for a filesystem in trouble, or None."""
    if r.low():
        return (f"disk {r.path}: {gib_text(r.free)} free, under the {gib_text(r.reserve)} "
                "reserve: huta grows no volume until space is freed")
    if r.over():
        return (f"disk {r.path}: {gib_text(r.free)} free; the data volumes may still grow into "
                f"{gib_text(r.outstanding)}, plus the {gib_text(r.reserve)} reserve: "
                "overcommitted")
    return None


BROWSE = ("off", "dirs", "files")
BROWSE_DEFAULT, WARN_DEFAULT = "dirs", 85


def browse(t: Target) -> str:
    """What `huta data du|ls` may name for a box (registry data.browse; docs/PLAN-data-files.md)."""
    return (t.data or {}).get("browse", BROWSE_DEFAULT)


def maint(t: Target) -> bool:
    """Whether boxes may rm/prune in the live release's cleanable directories and start the
    live release's [[maint]] (registry data.maint, default true; docs/PLAN-data-files.md D2, D4)."""
    return bool((t.data or {}).get("maint", True))


def maint_per_day(t: Target) -> int:
    """[[maint]] runs boxes may start in 24 hours, failures included (registry
    data.maint_per_day, default 12)."""
    return int((t.data or {}).get("maint_per_day", 12))


def output(t: Target) -> bool:
    """Whether a [[maint]] run's output (through the log gate) reaches the box (registry
    data.output, default false: it stays on the host for the operator)."""
    return bool((t.data or {}).get("output", False))


def rm(t: Target) -> bool:
    """Whether boxes may ask the owner to delete outside the cleanable directories, each delete
    a plan with an undo (registry data.rm, default true; docs/PLAN-data-files.md, D3)."""
    return bool((t.data or {}).get("rm", True))


def warn_at(t: Target) -> int:
    """The percent of blocks or inodes that sends the data warning (registry data.warn)."""
    return int((t.data or {}).get("warn", WARN_DEFAULT))


def volume_dev(where: Path) -> int:
    """The st_dev the mounted volume's files carry: its loop device's number. The walker checks
    its mount fd against it, so a path that isn't this volume is never walked."""
    return os.stat(loop_device(where)).st_rdev


def usage(platform: Platform, t: Target) -> tuple[int, int] | None:
    _img, where = data_paths(platform, t)
    if not mounted(where):
        return None
    s = os.statvfs(where)
    return (s.f_blocks - s.f_bfree) * s.f_frsize, s.f_blocks * s.f_frsize


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.huta-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        os.write(fd, text.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


# ------------------------------------------------------------------ backup

def backup_dir(platform: Platform, t: Target) -> Path:
    return platform.backup["dir"] / t.project / t.name


RSYNC = ["rsync", "-a", "--delete", "--numeric-ids", "--one-file-system", "--no-specials",
         "--no-devices", "--modify-window=-1"]   # -1: compare mtimes to the nanosecond


def thaw(where: Path) -> None:
    subprocess.run(["fsfreeze", "-u", str(where)], capture_output=True, timeout=30, cwd="/")


def copy_consistent(platform: Platform, t: Target, log, quiet: bool = False,
                    checksum: bool = False) -> Path:
    """A new backup generation of the volume, published only when complete:

      next/      built here: hard links to current/ for unchanged files (--link-dest), one rsync
                 pass while the app runs, then the filesystem is frozen and a second pass with
                 --checksum copies everything that differs (content, not just size and time)
      current/   the last complete generation (what ship and export read)
      previous/  the one before

    A transient systemd timer thaws the volume after 90 s even if huta dies while it is frozen.
    quiet=True: nothing writes (the release stopped the old slot), so one pass, no freeze.
    checksum=True (a [[maint]]'s recovery copy): that pass compares content, not size and
    mtime, so a file changed in place with the same size and mtime is never hard-linked from
    current/ (it costs a read of every file; the regular backups keep their two passes).
    Symlinks are copied as links, devices and specials are skipped, the copy never leaves the
    volume (--one-file-system). Returns current/."""
    if not platform.backup:
        raise DataError("no [backup] in huta.toml")
    _img, where = data_paths(platform, t)
    if not mounted(where):
        raise DataError(f"{where} is not mounted")
    try:
        ph = json.loads((platform.state_dir / "phases" / f"{t.project}--{t.name}.json").read_text())
    except (OSError, ValueError):
        ph = {}
    if ph.get("copied"):
        # An unfinished one-writer release owns current/ (its restore point): never rotate it
        # away (final reviews: codex #2, grok #1).
        raise DataError("a release was interrupted before its switch: run huta reconcile first")
    if (platform.state_dir / "phases" / f"{t.project}--{t.name}.import").exists():
        # Never publish a half-imported tree over the last good copy (grok #3).
        raise DataError("a data import was interrupted: no backup until it completes")
    root = platform.backup["dir"]
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    assert_root_dir(root)
    base = backup_dir(platform, t)
    for d in (base.parent, base):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    recover_publish(base)
    cur, nxt, prev = base / "current", base / "next", base / "previous"
    if nxt.exists():
        _rmtree(nxt)
    nxt.mkdir(mode=0o700)
    link = [f"--link-dest={cur}"] if cur.is_dir() else []
    t0 = time.monotonic()
    _run([*RSYNC, *link, *(["--checksum"] if checksum else []), f"{where}/", f"{nxt}/"],
         timeout=6 * 3600)
    if quiet:
        return _publish(base, nxt, t, t0, 0.0, log)
    loop_device(where)          # freeze only what is really this target's loop mount
    guard = f"huta-thaw-{t.project}-{t.name}-{os.getpid()}"
    _run(["systemd-run", "--quiet", f"--unit={guard}", f"--on-active={THAW_GUARD}",
          "/usr/sbin/fsfreeze", "-u", str(where)])
    frozen = 0.0
    import signal
    # A stop (SIGTERM) while frozen must still thaw: turn it into an exception so the finally
    # runs (grok #8). SIGKILL is what the transient thaw timer is for.
    old_term = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(143)))
    try:
        f0 = time.monotonic()
        try:
            _run(["fsfreeze", "-f", str(where)], timeout=30)
            _run([*RSYNC, "--checksum", f"{where}/", f"{nxt}/"], timeout=FREEZE_LIMIT)
        finally:
            thaw(where)
            frozen = time.monotonic() - f0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        subprocess.run(["systemctl", "stop", f"{guard}.timer"], capture_output=True, timeout=30,
                       cwd="/")
    return _publish(base, nxt, t, t0, frozen, log)


PUBLISH_WAIT = 3600       # seconds a rotation or a pin waits for the other


@contextmanager
def publish_lock(base: Path, wait: float | None = None):
    """Held only while a generation rotates (_publish, recover_publish) or is pinned by a
    snapshot (docs/PLAN-snapshot.md): a pin must never see a tree half-renamed or half-removed.
    Short, and separate from the target lock, so a snapshot never waits for a release."""
    fd = os.open(base / ".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        end = time.monotonic() + (PUBLISH_WAIT if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise DataError(f"{base}: a backup generation is being rotated or pinned")
                time.sleep(0.5)
        yield
    finally:
        os.close(fd)


def recover_publish(base: Path) -> None:
    """A crash between the two renames of _publish leaves no current/: the previous complete
    generation becomes current again (codex code review #13)."""
    if not base.is_dir():
        return
    with publish_lock(base):
        _recover(base)


def _recover(base: Path) -> None:
    """recover_publish's work; the caller holds publish_lock."""
    cur, prev = base / "current", base / "previous"
    if not cur.exists() and prev.is_dir() and not prev.is_symlink():
        os.rename(prev, cur)


def copy_time(base: Path) -> float | None:
    """When current/ was published: its directory's mtime, set by _publish (rsync keeps the
    source's times on the tree; renames don't change it). None without a copy."""
    cur = base / "current"
    try:
        st = os.lstat(cur)
    except FileNotFoundError:
        return None
    return st.st_mtime if os.path.isdir(cur) and not cur.is_symlink() else None


def _publish(base: Path, nxt: Path, t: Target, t0: float, frozen: float, log) -> Path:
    cur, prev = base / "current", base / "previous"
    os.chmod(nxt, 0o700)
    _run(["sync", "-f", str(nxt)], timeout=600)
    with publish_lock(base):
        os.utime(nxt)                # the generation's time (copy_time), set last
        if prev.exists():
            _rmtree(prev)
        if cur.exists():
            os.rename(cur, prev)
        os.rename(nxt, cur)
    log(f"backup copy of {t.project}/{t.name}: {time.monotonic() - t0:.1f} s"
        + (f", frozen {frozen:.2f} s" if frozen else ", quiet (nothing running)"))
    return cur


def restore_copy(platform: Platform, project: Project, t: Target, log) -> None:
    """Put the last copy back onto the volume (nothing may run). Used when a non-concurrent
    release fails before its switch: the new slot may have written, the copy was taken after
    the old slot stopped, so nothing is lost."""
    recover_publish(backup_dir(platform, t))
    cur = backup_dir(platform, t) / "current"
    _img, where = data_paths(platform, t)
    if not cur.is_dir() or not mounted(where):
        raise DataError("no copy to restore, or the volume is not mounted")
    _run([*RSYNC, f"{cur}/", f"{where}/"], timeout=6 * 3600)
    os.chown(where, project.uid, project.uid)
    os.chmod(where, 0o700)
    log(f"data restored from the copy taken before the release")


# ------------------------------------------------------------------ restore points (DESIGN-v2 §2)
# A copy taken for one release and kept apart from the current/previous rotation, so a later
# restore plan can still reach it. Hard links to current/: no extra space until files change
# (rsync replaces files, never edits them in place, so a pin never changes under it).

PIN_RE = re.compile(r"[0-9a-f]{8}")


def pins_dir(platform: Platform, t: Target) -> Path:
    return backup_dir(platform, t) / "pins"


def fingerprint(d: Path) -> str:
    """What a pin holds, as one hash: every entry's path, type, size, mode and mtime."""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(d, followlinks=False):
        dirs.sort()
        for name in sorted(files + [x for x in dirs if os.path.islink(os.path.join(root, x))]):
            f = os.path.join(root, name)
            st = os.lstat(f)
            h.update(f"{os.path.relpath(f, d)}\0{st.st_mode}\0{st.st_size}\0{st.st_mtime_ns}\n"
                     .encode())
    return h.hexdigest()


def pin_copy(platform: Platform, t: Target, rid: str) -> tuple[Path, str]:
    """Pin current/ (just taken, nothing running) for release rid. Returns (path, fingerprint)."""
    if not PIN_RE.fullmatch(rid):
        raise DataError(f"bad release id {rid!r}")
    base = backup_dir(platform, t)
    cur, pins = base / "current", pins_dir(platform, t)
    if not cur.is_dir() or cur.is_symlink():
        raise DataError("no copy to pin")
    pins.mkdir(mode=0o700, exist_ok=True)
    dst, tmp = pins / rid, pins / f".{rid}.tmp"
    for x in (dst, tmp):
        if x.exists():
            _rm_pin(x)
    _run(["cp", "-a", "-l", "--", str(cur), str(tmp)], timeout=3600)
    os.rename(tmp, dst)
    return dst, fingerprint(dst)


def restore_pin(platform: Platform, project: Project, t: Target, path: Path, fp: str, log,
                checksum: bool = False) -> None:
    """Put a pinned copy back onto the volume (nothing may run), if it is still what was
    pinned. checksum=True (a [[maint]]'s undo) compares content, so a file changed with the
    same size and mtime is put back too."""
    if path.parent != pins_dir(platform, t) or not PIN_RE.fullmatch(path.name) \
            or not path.is_dir() or path.is_symlink():
        raise DataError(f"{path} is not one of this target's restore points")
    if fingerprint(path) != fp:
        raise DataError(f"restore point {path.name} changed since it was pinned; refusing it")
    _img, where = data_paths(platform, t)
    if not mounted(where):
        raise DataError(f"{where} is not mounted")
    _run([*RSYNC, *(["--checksum"] if checksum else []), f"{path}/", f"{where}/"],
         timeout=6 * 3600)
    os.chown(where, project.uid, project.uid)
    os.chmod(where, 0o700)
    log(f"data restored from restore point {path.name}")


def drop_pin(platform: Platform, t: Target, rid: str) -> None:
    p = pins_dir(platform, t) / rid
    if PIN_RE.fullmatch(rid) and p.exists():
        _rm_pin(p)


def _rm_pin(p: Path) -> None:
    if p.is_symlink() or p.parent.name != "pins" or not re.fullmatch(r"\.?[0-9a-f]{8}(\.tmp)?", p.name):
        raise DataError(f"refusing to remove {p}")
    _run(["rm", "-rf", "--one-file-system", "--", str(p)], timeout=3600)


def _rmtree(p: Path) -> None:
    """Remove one of huta's own backup generations (never follows links)."""
    if p.is_symlink() or p.name not in ("next", "previous"):
        raise DataError(f"refusing to remove {p}")
    _run(["rm", "-rf", "--one-file-system", "--", str(p)], timeout=3600)


def ship(platform: Platform, t: Target, log) -> str:
    """Run the platform's ship command. 'ok', 'skipped' (exit 75) or raises."""
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
           "HUTA_BACKUP_DIR": str(backup_dir(platform, t) / "current"),
           "HUTA_PROJECT": t.project, "HUTA_TARGET": t.name}
    r = _run(platform.backup["ship"], timeout=4 * 3600, check=False, env=env)
    if r.returncode == 75:
        log(f"ship skipped (target unavailable): {(r.stdout + r.stderr).strip()[-200:]}")
        return "skipped"
    if r.returncode != 0:
        raise DataError(f"ship failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-300:]}")
    return "ok"


def backup(platform: Platform, t: Target, st, log, do_ship: bool = True,
           quiet: bool = False) -> str:
    """Copy, then ship; record both separately. Caller holds the target lock. A failed copy
    raises (current/ stays the last good one); a failed ship is recorded and raised."""
    if not t.data or t.data["backup"] == "off":
        return "backups are off for this target"
    copy_consistent(platform, t, log, quiet=quiet)
    stamp = backup_dir(platform, t) / "last.json"
    rec = {"ts": time.time(), "shipped": "not shipped"}
    try:
        if do_ship:
            rec["shipped"] = ship(platform, t, log)
            rec["shipped_ts"] = time.time() if rec["shipped"] == "ok" else None
    except DataError as e:
        rec["shipped"] = "failed"
        raise DataError(f"copied locally, but {e}")
    finally:
        old = last_backup(platform, t) or {}
        if rec.get("shipped_ts") is None and old.get("shipped_ts"):
            rec["shipped_ts"] = old["shipped_ts"]      # keep when it last reached off-site
        _write(stamp, json.dumps(rec) + "\n")
        os.chmod(stamp, 0o600)
        st.event("backup", f"local copy ok, ship {rec['shipped']}", None, t.project, t.name)
    return f"local copy ok, ship {rec['shipped']}"


def last_backup(platform: Platform, t: Target) -> dict | None:
    if not platform.backup:
        return None
    try:
        return json.loads((backup_dir(platform, t) / "last.json").read_text())
    except (OSError, ValueError):
        return None


def last_backup_text(platform: Platform, t: Target) -> str:
    if not t.data:
        return "no data"
    if t.data["backup"] == "off":
        return "backups OFF (operator's choice)"
    b = last_backup(platform, t)
    if not b:
        return "no backup yet"
    age = (time.time() - b["ts"]) / 3600
    off = (f"off-site {(time.time() - b['shipped_ts']) / 3600:.1f} h ago"
           if b.get("shipped_ts") else "never off-site")
    return f"local copy {age:.1f} h ago, last ship {b['shipped']}, {off}"


# ------------------------------------------------------------------ import / export

def import_dir(platform: Platform, project: Project, t: Target, src: Path, marker: Path,
               log) -> None:
    """Copy an existing directory into the volume (caller checked nothing runs). A marker file
    blocks every start and release of the target until the import has completed, so a crash
    mid-import can't run code on half the data (codex code review #15)."""
    src = Path(src)
    if not src.is_dir() or src.is_symlink():
        raise DataError(f"{src} is not a directory")
    _img, where = data_paths(platform, t)
    if not mounted(where):
        raise DataError(f"{where} is not mounted")
    _write(marker, f"{src}\n")
    # Symlinks are copied as links (never followed), devices and specials skipped; ownership
    # is set by rsync itself (--chown), so no root walk over the tree afterwards.
    _run(["rsync", "-a", "--numeric-ids", "--no-specials", "--no-devices", "--one-file-system",
          f"--chown={project.uid}:{project.uid}", f"{src}/", f"{where}/"], timeout=6 * 3600)
    os.chown(where, project.uid, project.uid)
    os.chmod(where, 0o700)
    marker.unlink()
    log(f"imported {src} into {project.name}/{t.name}")


def export_tar(platform: Platform, t: Target, paths: list[str], out) -> None:
    """tar of the last backup copy (or parts of it) to a binary stream."""
    recover_publish(backup_dir(platform, t))
    cur = backup_dir(platform, t) / "current"
    if not cur.is_dir():
        raise DataError("no backup copy yet: run huta backup first")
    for p in paths:
        if p.startswith("/") or ".." in Path(p).parts or not re.fullmatch(r"[A-Za-z0-9._/-]+", p):
            raise ConfigError(f"bad path {p!r}")
        # The app made this tree: no part of the path may be a symlink, or tar would follow it
        # out of the copy (`logs -> /etc`, then `logs/shadow`; codex code review #6).
        walk = cur
        for part in Path(p).parts:
            walk = walk / part
            if walk.is_symlink():
                raise ConfigError(f"{p}: {walk.relative_to(cur)} is a symlink; refusing")
            if not walk.exists():
                raise ConfigError(f"{p}: not in the copy")
    proc = subprocess.Popen(["tar", "-C", str(cur), "--numeric-owner", "-cf", "-", "--",
                             *(paths or ["."])], stdout=subprocess.PIPE, cwd="/")
    assert proc.stdout
    while chunk := proc.stdout.read(1 << 20):
        out.write(chunk)
    if proc.wait() != 0:
        raise DataError("tar failed")
