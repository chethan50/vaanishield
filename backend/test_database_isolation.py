"""Safe isolation probes: real database rejection is intercepted before connect."""
import contextlib
import hashlib
import os
from pathlib import Path
import sqlite3
from sqlite3 import connect as cached_connect
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from services import database
from services import database_test_isolation as guard


def _spawn_database_probe(queue):
    with contextlib.closing(database.get_connection()) as connection:
        queue.put((str(Path(database.DB_PATH).resolve()),connection.execute("SELECT 1").fetchone()[0]))


class DatabaseIsolationTests(unittest.TestCase):
    def test_registered_disposable_fixture_and_memory_succeed(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"fixture.sqlite3"
            with patch.object(database,"DB_PATH",path), contextlib.closing(database.get_connection()) as conn:
                conn.execute("CREATE TABLE safety(value TEXT)")
                conn.execute("INSERT INTO safety VALUES('disposable')")
                conn.commit()
                self.assertEqual(conn.execute("SELECT value FROM safety").fetchone()[0],"disposable")
            self.assertTrue(path.exists())
        with contextlib.closing(sqlite3.connect(":memory:")) as conn:
            self.assertEqual(conn.execute("SELECT 1").fetchone()[0],1)

    def test_workspace_resolution_blocked_before_mocked_connect(self):
        with patch.object(database,"DB_PATH",guard.WORKSPACE_DATABASE), patch("services.database.sqlite3.connect") as connection:
            with self.assertRaisesRegex(guard.TestDatabaseIsolationError,"Blocked SQLite test access"):
                database.get_connection()
            connection.assert_not_called()

    def test_normal_conversation_import_cannot_bypass_boundary(self):
        from services.conversation_service import create_conversation
        from backend.test_llm_integration import make_principal
        with patch.object(database,"DB_PATH",guard.WORKSPACE_DATABASE), patch("services.database.sqlite3.connect") as connection:
            with self.assertRaises(guard.TestDatabaseIsolationError):
                create_conversation(make_principal())
            connection.assert_not_called()

    def test_resolved_alias_uri_symlink_and_hardlink_rejection(self):
        protected=guard.WORKSPACE_DATABASE
        for candidate in (protected,protected.parent/".."/"data"/protected.name,protected.as_uri()+"?mode=rw"):
            with self.subTest(path=str(candidate)),self.assertRaises(guard.TestDatabaseIsolationError):
                guard.validate_database_path(candidate)
        with tempfile.TemporaryDirectory() as td:
            fake=Path(td)/"protected.sqlite3";fake.write_bytes(b"protected sentinel")
            alias=Path(td)/"alias.sqlite3"
            os.link(fake,alias)
            with patch.object(guard,"WORKSPACE_DATABASE",fake),self.assertRaises(guard.TestDatabaseIsolationError):
                guard.validate_database_path(alias)
            # Symlink capability is optional on Windows; hard-link identity above is mandatory.
            link=Path(td)/"symlink.sqlite3"
            try:link.symlink_to(protected)
            except OSError:return
            with self.assertRaises(guard.TestDatabaseIsolationError):guard.validate_database_path(link)

    def test_raw_cached_and_native_sqlite_connections_are_guarded(self):
        import _sqlite3
        with tempfile.TemporaryDirectory() as td:
            fake=Path(td)/"protected.sqlite3";fake.write_bytes(b"never opened")
            before=hashlib.sha256(fake.read_bytes()).hexdigest()
            with patch.object(guard,"WORKSPACE_DATABASE",fake):
                for connect in (sqlite3.connect,cached_connect,_sqlite3.connect):
                    with self.assertRaises(guard.TestDatabaseIsolationError):connect(fake)
            self.assertEqual(hashlib.sha256(fake.read_bytes()).hexdigest(),before)
            with patch.object(guard,"WORKSPACE_DATABASE",fake):
                for operation in (lambda:fake.write_bytes(b'bad'),lambda:fake.unlink(),lambda:fake.rename(fake.with_suffix('.moved'))):
                    with self.assertRaises(guard.TestDatabaseIsolationError):operation()
                self.assertEqual(fake.read_bytes(),b'never opened')

    def test_attach_and_vacuum_into_are_guarded(self):
        with tempfile.TemporaryDirectory() as td, contextlib.closing(cached_connect(":memory:")) as conn:
            fake=Path(td)/"protected.sqlite3";fake.write_bytes(b"unchanged")
            with patch.object(guard,"WORKSPACE_DATABASE",fake):
                for sql in ("ATTACH DATABASE ? AS unsafe","VACUUM INTO ?"):
                    with self.assertRaises(sqlite3.DatabaseError):conn.execute(sql,(str(fake),))
            self.assertEqual(fake.read_bytes(),b"unchanged")

    def test_unregistered_path_fails_closed(self):
        with self.assertRaises(guard.TestDatabaseIsolationError):
            guard.validate_database_path(guard.WORKSPACE/"scratch"/"not-designated.sqlite3")
        with self.assertRaises(guard.TestDatabaseIsolationError):
            sqlite3.Connection(':memory:')

    def test_child_environment_replacement_keeps_designated_default(self):
        code="from services import database; from pathlib import Path; import os; assert Path(database.DB_PATH).resolve()==Path(os.environ['VAANISHIELD_TEST_DATABASE']).resolve(); c=database.get_connection(); c.execute('SELECT 1'); c.close(); print('isolated child ok')"
        result=subprocess.run([sys.executable,"-c",code],env={"SYSTEMROOT":os.environ.get("SYSTEMROOT","")},capture_output=True,text=True,timeout=30,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),cwd=guard.WORKSPACE)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("isolated child ok",result.stdout)

    def test_children_cannot_disable_startup_hook(self):
        for option in ("-I","-S","-E","-IS"):
            with self.assertRaises(guard.TestDatabaseIsolationError):subprocess.run([sys.executable,option,"-c","pass"])
        with self.assertRaises(guard.TestDatabaseIsolationError):subprocess.run('python -S -c "pass"',shell=True)

    def test_production_default_is_unchanged_without_test_detection(self):
        # Pure resolution probe; never opens the real database.
        with patch.object(guard,"test_execution",return_value=False):
            self.assertEqual(guard.default_database(guard.WORKSPACE_DATABASE),guard.WORKSPACE_DATABASE)
            guard.validate_database_path(guard.WORKSPACE_DATABASE)

    def test_root_marker_and_path_validation_in_child(self):
        code="from services.database_test_isolation import configure_disposable,TestDatabaseIsolationError,WORKSPACE_DATABASE; import tempfile; t=tempfile.TemporaryDirectory();\ntry: configure_disposable(t.name,WORKSPACE_DATABASE)\nexcept TestDatabaseIsolationError: print('invalid target blocked')\nelse: raise AssertionError('unsafe designation accepted')"
        result=subprocess.run([sys.executable,"-c",code],capture_output=True,text=True,timeout=30,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("invalid target blocked",result.stdout)
        bad_marker="import os,sqlite3; from services.database_test_isolation import TestDatabaseIsolationError; os.environ['VAANISHIELD_TEST_TOKEN']='invalid';\ntry: sqlite3.connect(':memory:')\nexcept TestDatabaseIsolationError: print('bad marker blocked')\nelse: raise AssertionError('invalid isolation accepted')"
        result=subprocess.run([sys.executable,"-c",bad_marker],capture_output=True,text=True,timeout=30,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('bad marker blocked',result.stdout)

    def test_child_normal_conversation_module_uses_disposable_copy(self):
        code="from services.conversation_service import create_conversation; from backend.test_llm_integration import make_principal; from services import database; import os; assert str(database.DB_PATH)==os.environ['VAANISHIELD_TEST_DATABASE']; create_conversation(make_principal()); print('conversation isolated')"
        result=subprocess.run([sys.executable,"-c",code],capture_output=True,text=True,timeout=30,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("conversation isolated",result.stdout)

    def test_startup_marker_rejects_raw_sqlite_before_application_import(self):
        with tempfile.TemporaryDirectory() as td:
            protected=Path(td)/"sentinel.sqlite3";protected.write_bytes(b"must not be opened")
            code="import sys,sqlite3; assert 'sitecustomize' in sys.modules; from services import database_test_isolation as g; from pathlib import Path; g.WORKSPACE_DATABASE=Path(sys.argv[1]);\ntry: sqlite3.connect(sys.argv[1])\nexcept g.TestDatabaseIsolationError: print('raw startup rejection')\nelse: raise AssertionError('SQLite opened the protected sentinel')"
            result=subprocess.run([sys.executable,"-c",code,str(protected)],capture_output=True,text=True,timeout=30,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("raw startup rejection",result.stdout)
            self.assertEqual(protected.read_bytes(),b"must not be opened")

    def test_historical_runner_delegates_to_guarded_launcher(self):
        result=subprocess.run([sys.executable,str(guard.WORKSPACE/"scratch/run_transaction1_checks.py"),
            "backend.test_database_isolation.DatabaseIsolationTests.test_registered_disposable_fixture_and_memory_succeed"],
            capture_output=True,text=True,timeout=30,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("1 tests, 0 failures, 0 errors",result.stdout)

    def test_raw_worker_thread_connection_is_guarded(self):
        from concurrent.futures import ThreadPoolExecutor
        def read_memory():
            with contextlib.closing(cached_connect(":memory:")) as conn:
                return conn.execute("SELECT 1").fetchone()[0]
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(pool.submit(read_memory).result(),1)

    def test_multiprocessing_spawn_inherits_disposable_database(self):
        import multiprocessing
        context=multiprocessing.get_context('spawn')
        queue=context.Queue()
        process=context.Process(target=_spawn_database_probe,args=(queue,))
        process.start()
        try:
            path,value=queue.get(timeout=20)
            process.join(timeout=10)
            self.assertEqual(process.exitcode,0)
            self.assertEqual(Path(path),Path(os.environ['VAANISHIELD_TEST_DATABASE']).resolve())
            self.assertEqual(value,1)
        finally:
            if process.is_alive():process.terminate();process.join(timeout=5)
            queue.close();queue.join_thread()
