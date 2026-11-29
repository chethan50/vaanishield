"""Canonical unittest launcher: initialize only a verified disposable database copy."""
import contextlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from services.database_test_isolation import configure_disposable, install, WORKSPACE


def main(report_prefix="isolated"):
    install()
    args=sys.argv[1:]
    if not args:
        raise SystemExit("Usage: python -m scripts.run_isolated_tests backend|frontend [test names] OR test.module [test names]")
    suite=args[0]
    if suite in {"backend", "frontend", "services"}:
        excluded={"test_prisma.py", "test_timbre.py"} if suite=="backend" else set()
        modules=args[1:] or [f"{suite}.{p.stem}" for p in sorted((WORKSPACE/suite).glob("test_*.py")) if p.name not in excluded]
    else:
        modules=args
        suite="selected"
    log=WORKSPACE/"reports"/f"{report_prefix}_{suite}_tests.txt"
    with tempfile.TemporaryDirectory(prefix="vaanishield-isolated-") as td:
        target=Path(td)/"regression.sqlite3"
        configure_disposable(td,target)
        # File copy is read-only at the source; SQLite opens only the destination.
        shutil.copy2(WORKSPACE/"data/vaanishield.db",target)
        from services import database, seed_data, account_application_service
        with contextlib.ExitStack() as stack, log.open("w",encoding="utf-8") as out:
            stack.enter_context(patch.object(database,"DB_PATH",target))
            stack.enter_context(patch.object(seed_data,"DB_PATH",target,create=True))
            stack.enter_context(patch.object(account_application_service,"DOCUMENT_ROOT",Path(td)/"documents"))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(out))
            database.initialize_database()
            out.write("Verified disposable root; workspace DB is not opened by SQLite.\nModules: "+repr(modules)+"\n")
            result=unittest.TextTestRunner(stream=out,verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(modules))
    print(f"{suite}: {result.testsRun} tests, {len(result.failures)} failures, {len(result.errors)} errors, {len(result.skipped)} skipped. Log: {log}")
    return int(not result.wasSuccessful())


if __name__=="__main__":
    raise SystemExit(main())
