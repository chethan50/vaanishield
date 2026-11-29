"""Install a dependency-free startup hook in this project's existing virtualenv."""
from pathlib import Path
import sys
import sysconfig

ROOT=Path(__file__).resolve().parents[1]
CONTENT=("import os, sys; sys.path.insert(0, os.path.dirname(sys.prefix)); "
         "from services.database_test_isolation import install; install()\n")


def main():
    if Path(sys.prefix).resolve() != (ROOT/".venv").resolve():
        raise SystemExit("Use this project's .venv Python; no global interpreter is modified.")
    target=Path(sysconfig.get_path("purelib"))/"vaanishield_test_isolation.pth"
    if target.exists():
        if target.read_text(encoding="utf-8")!=CONTENT:
            raise SystemExit("An existing different hook was preserved; review it before installing.")
    else:
        target.write_text(CONTENT,encoding="utf-8")
    print("Verified project-venv test startup hook:",target)


if __name__=="__main__":
    main()
