"""Fail-closed SQLite access during automated tests; inactive for normal application use.

This is an accidental-write safeguard, not a sandbox against hostile Python code.
"""
import functools
import json
import os
from pathlib import Path
import re
import sys
import threading
from sqlite3 import connect as _native_connect
from urllib.parse import unquote, urlsplit, parse_qs

WORKSPACE = Path(__file__).resolve().parents[1]
WORKSPACE_DATABASE = WORKSPACE / "data" / "vaanishield.db"
_active = False
_installed = False
_roots = set()
_files = set()
_default = None
_root = None
_token = None
_pending = threading.local()
PREFIX = "VAANISHIELD_TEST_"


class TestDatabaseIsolationError(RuntimeError):
    """No SQLite connection is opened when test isolation cannot be established."""


def test_execution():
    global _active
    if _active:
        return True
    args = list(sys.argv) + list(getattr(sys, "orig_argv", ()))
    detected = os.environ.get(PREFIX + "ACTIVE") == "1" or any(
        "unittest" in arg or "pytest" in arg or
        re.search(
            r"(?:^|[\\/.])test_[^\\/]*|run_.*(?:checks|tests)\.py$|(?:^|[\\/])scratch[\\/]|(?:^|[\\/.])evaluate_[^\\/]*\.py$",
            arg,
        )
        for arg in args)
    if not detected:
        frame = sys._getframe(1)
        while frame:
            module = frame.f_globals.get("__name__", "")
            filename = Path(frame.f_code.co_filename).name
            if module.startswith(("unittest.", "_pytest.", "pytest.")) or filename.startswith("test_"):
                detected = True
                break
            frame = frame.f_back
    if detected:
        _active = True
        os.environ[PREFIX + "ACTIVE"] = "1"
    return detected


def _resolved(value):
    return Path(os.fsdecode(value)).expanduser().resolve()


def _within(path, root):
    return path == root or root in path.parents


def _workspace_file(path):
    if _within(path, WORKSPACE / "data"):
        return True
    try:
        return path.exists() and WORKSPACE_DATABASE.exists() and os.path.samefile(path, WORKSPACE_DATABASE)
    except OSError:
        return True  # Failed identity checks are not permission to connect.


def _safe_root(root):
    path = _resolved(root)
    if _within(path, WORKSPACE) or path == Path(path.anchor) or not path.is_dir():
        raise TestDatabaseIsolationError("Test database root must be an existing disposable directory outside the workspace.")
    return path


def configure_disposable(root, database):
    """Explicitly designate a fresh temporary root before importing application code."""
    import secrets
    global _active, _root, _default, _token
    _active = True
    path = _safe_root(root)
    if path not in _roots and _roots.isdisjoint(path.parents):
        raise TestDatabaseIsolationError("Designated root was not created by an observed disposable TemporaryDirectory fixture.")
    target = _resolved(database)
    if not _within(target, path) or target == path or _workspace_file(target):
        raise TestDatabaseIsolationError("Disposable database must resolve inside its designated temporary root.")
    token = secrets.token_hex(24)
    (path / ".vaanishield-test-root").write_text(token, encoding="ascii")
    _root, _default, _token = path, target, token
    _roots.add(path)
    os.environ.update({PREFIX + "ACTIVE":"1", PREFIX + "ROOT":str(path),
                       PREFIX + "DATABASE":str(target), PREFIX + "TOKEN":token})
    return target


def _inherit():
    global _root, _default, _token
    raw = os.environ.get(PREFIX + "ROOT")
    db = os.environ.get(PREFIX + "DATABASE")
    token = os.environ.get(PREFIX + "TOKEN")
    if not any((raw, db, token)):
        return
    if not all((raw, db, token)):
        raise TestDatabaseIsolationError("Incomplete inherited disposable database configuration.")
    root = _safe_root(raw)
    marker = root / ".vaanishield-test-root"
    if not marker.is_file() or marker.read_text(encoding="ascii") != token:
        raise TestDatabaseIsolationError("Disposable database designation marker is missing or invalid.")
    target = _resolved(db)
    if not _within(target, root) or target == root or _workspace_file(target):
        raise TestDatabaseIsolationError("Inherited test database resolves outside its designated root.")
    _root, _default, _token = root, target, token
    _roots.add(root)


def default_database(production_path):
    if test_execution():
        _inherit()
        return _default if _default is not None else production_path
    return production_path


def validate_database_path(database):
    """Resolve paths/URIs/symlinks and identity before SQLite can open anything."""
    if not test_execution():
        return
    _ensure_profile()
    _inherit()
    raw = os.fsdecode(database)
    if raw == ":memory:":
        return
    if raw.startswith("file:"):
        parsed = urlsplit(raw)
        raw = unquote(parsed.path)
        if parsed.netloc:
            raw = "//" + parsed.netloc + raw
        if re.match(r"^/[A-Za-z]:", raw):
            raw = raw[1:]
        # Named memory databases cannot touch a disk file, but cannot alias live data.
        if parse_qs(parsed.query).get("mode") == ["memory"] and not _workspace_file(_resolved(raw)):
            return
    if not raw:
        raise TestDatabaseIsolationError("Unnamed SQLite temporary databases must use explicit :memory: or a designated path.")
    path = _resolved(raw)
    if _workspace_file(path) or (path not in _files and _roots.isdisjoint(path.parents)):
        raise TestDatabaseIsolationError(
            "Blocked SQLite test access: resolved database is not explicitly disposable. "
            "Run python -m scripts.run_isolated_tests <test module(s)> or use a registered TemporaryDirectory fixture.")


def _audit(event, args):
    # Test setup/teardown can also damage a database through copy/remove/open,
    # without SQLite. Reads (including the runner's source copy) stay allowed.
    targets=()
    if event=="open" and isinstance(args[0],(str,bytes,os.PathLike)):
        mode=args[1] or ""
        flags=args[2] or 0
        if any(c in mode for c in 'wa+') or flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):
            targets=(args[0],)
    elif event in {"os.remove","os.truncate","os.chmod","os.utime"}:
        targets=(args[0],)
    elif event in {"os.rename","os.replace"}:
        targets=args[:2]
    if targets and test_execution():
        protected=_resolved(WORKSPACE_DATABASE)
        for target in targets:
            if not isinstance(target,(str,bytes,os.PathLike)):
                continue
            path=_resolved(target)
            same=path==protected or path in {Path(str(protected)+s) for s in ('-wal','-shm','-journal')}
            if not same and path.exists() and protected.exists():
                same=os.path.samefile(path,protected)
            if same:
                raise TestDatabaseIsolationError("Blocked test filesystem mutation of the protected workspace database or its sidecars.")
    if event not in {"sqlite3.connect", "sqlite3.connect/handle", "tempfile.mkdtemp", "tempfile.mkstemp"}:
        return
    if not test_execution():
        return
    if event.startswith("tempfile."):
        path = _resolved(args[0])
        if not _within(path, WORKSPACE):
            (_roots if event.endswith("mkdtemp") else _files).add(path)
        return
    if event == "sqlite3.connect":
        if not getattr(sys.getprofile(),"_vaanishield_isolation",False):
            _ensure_profile()
            raise TestDatabaseIsolationError("SQLite test access began before this thread's startup safeguard; retry through database.get_connection or the isolated runner.")
        if not getattr(_pending,"connect_depth",0):
            raise TestDatabaseIsolationError("Direct SQLite Connection construction is blocked in tests; use sqlite3.connect so initialization can be guarded.")
        validate_database_path(args[0])
    else:
        # This audit event precedes Connection.__init__. The test-only C-return
        # observer installs the authorizer after init, including cached aliases.
        import sqlite3
        def authorize(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_ATTACH:
                try:
                    validate_database_path(arg1)
                except (TestDatabaseIsolationError, ValueError, TypeError, OSError):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        waiting = getattr(_pending,"connections",[])
        waiting.append((args[0],authorize))
        _pending.connections=waiting


def _ensure_profile():
    current=sys.getprofile()
    if getattr(current,"_vaanishield_isolation",False):
        return
    def initialized(frame,event,function):
        # Most profile events are unrelated Python work. Keep that fast path
        # free of thread-local/path lookups to avoid slowing application tests.
        if function is _native_connect:
            if event=="c_call":
                _pending.connect_depth=getattr(_pending,"connect_depth",0)+1
            elif event in {"c_return","c_exception"}:
                _pending.connect_depth=max(0,getattr(_pending,"connect_depth",0)-1)
                waiting=getattr(_pending,"connections",None)
                _pending.connections=[]
                if waiting and event=="c_return":
                    for connection,authorizer in waiting:
                        connection.set_authorizer(authorizer)
        if current is not None:
            current(frame,event,function)
    initialized._vaanishield_isolation=True
    sys.setprofile(initialized)
    if not getattr(threading.getprofile(),"_vaanishield_isolation",False):
        threading.setprofile(initialized)


def _install_children():
    import subprocess
    original = subprocess.Popen.__init__
    @functools.wraps(original)
    def launch(self, args, *positional, **kwargs):
        if test_execution():
            argv = [os.fsdecode(a) for a in args] if isinstance(args, (list, tuple)) else [str(args)]
            executable = Path(argv[0]).name.lower() if argv else ""
            command=" ".join(argv)
            python_command="python" in executable or executable in {"py", "py.exe", "pypy", "pypy.exe"} or bool(re.search(r"\bpython(?:\.exe)?\b",command,re.I))
            if python_command and re.search(r"(?:^|\s)-[A-Za-z]*[ISE][A-Za-z]*(?=\s|$)",command):
                raise TestDatabaseIsolationError("Python test children may not disable the isolation startup hook (-I/-S/-E).")
            if len(positional) > 8:
                raise TestDatabaseIsolationError("Pass child env by keyword so test isolation can be propagated.")
            env = dict(os.environ if kwargs.get("env") is None else kwargs["env"])
            for key in ("ACTIVE", "ROOT", "DATABASE", "TOKEN"):
                configured = {"ROOT":_root, "DATABASE":_default, "TOKEN":_token}
                value = configured.get(key) or os.environ.get(PREFIX + key)
                if value is not None:
                    env[PREFIX + key] = str(value)
            env[PREFIX + "ACTIVE"] = "1"
            old = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(WORKSPACE) + (os.pathsep + old if old else "")
            kwargs["env"] = env
        return original(self, args, *positional, **kwargs)
    subprocess.Popen.__init__ = launch


def install():
    global _installed
    if not _installed:
        _installed = True
        sys.addaudithook(_audit)
        _install_children()
    if test_execution():
        _inherit()
        _ensure_profile()
