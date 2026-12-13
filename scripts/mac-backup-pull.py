"""Pull completed Pi snapshots via outbound SSH; launchd retries hourly.

One owner-only ZIP per UTC day, no automatic deletion. The archive is not
encrypted: keep it on a private encrypted volume and outside cloud sync.
"""
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

SSH = ["ssh", "-oBatchMode=yes", "-oConnectTimeout=10", "raspi"]
BOOKS = ("main.db", "crypto.db", "tradflow.db")


def verify(archive: Path) -> int:
    with zipfile.ZipFile(archive) as z:
        manifest = json.loads(z.read("manifest.json"))
        required = {"wealth.db", *BOOKS}
        if manifest["admissions"]:
            required.add("paper_admissions.db")
        if set(manifest["sha256"]) != required:
            raise ValueError("incomplete generation")
        for name in required:
            if hashlib.sha256(z.read(name)).hexdigest() != manifest["sha256"][name]:
                raise ValueError(f"digest mismatch: {name}")
        return int(manifest["oldest"])


def pull() -> None:
    os.umask(0o077)
    now = dt.datetime.now(dt.UTC)
    dest = Path.home() / f"HedgeFund-backup-{now.date()}.zip"
    if dest.exists():
        oldest = verify(dest)
    else:
        result = subprocess.check_output(SSH + [
            "cd ~ && ls -t hedgefund-backups/hourly/data-*.db | head -1; "
            "ls -t hedgefund-paper-backups/paper-*/complete | head -1"
        ], text=True, timeout=30)
        wealth, marker = result.splitlines()
        if not re.fullmatch(r"hedgefund-backups/hourly/data-\d{8}-\d{4}\.db", wealth) or not re.fullmatch(
            r"hedgefund-paper-backups/paper-\d{8}T\d{12}Z/complete", marker
        ):
            raise ValueError("unexpected snapshot path")
        flag = subprocess.check_output(SSH + ["cat " + marker], timeout=30).strip()
        if flag not in (b"", b"paper_admissions"):
            raise ValueError("unknown paper snapshot format")
        books = BOOKS + (("paper_admissions.db",) if flag else ())
        files = {"wealth.db": wealth, **{name: str(Path(marker).with_name(name)) for name in books}}
        paths = " ".join(files.values())
        hashes = subprocess.check_output(SSH + ["sha256sum " + paths], text=True, timeout=30)
        digests = {path: sha for sha, path in (line.split() for line in hashes.splitlines())}
        times = subprocess.check_output(SSH + ["stat -c %Y " + paths], text=True, timeout=30)
        oldest = min(map(int, times.splitlines()))
        if not 0 <= now.timestamp() - oldest < 7200:
            raise ValueError("snapshot is stale or future dated")
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            archive = Path(tmp) / "generation.zip"
            with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
                for name, remote in files.items():
                    target = Path(tmp) / name
                    subprocess.run(["rsync", "-q", "--timeout=60", "-e", "ssh -oBatchMode=yes",
                                    "raspi:" + remote, str(target)], check=True, timeout=120)
                    if hashlib.sha256(target.read_bytes()).hexdigest() != digests[remote]:
                        raise ValueError(f"transfer mismatch: {name}")
                    with closing(sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                            raise ValueError(f"integrity failure: {name}")
                    z.write(target, name)
                z.writestr("manifest.json", json.dumps({
                    "oldest": oldest, "admissions": bool(flag), "sources": files,
                    "sha256": {name: digests[path] for name, path in files.items()},
                }))
            verify(archive)
            os.link(archive, dest)
    # A retry acknowledges the actual snapshot age, not the time of the retry.
    subprocess.run(SSH + [f"cd ~/hedgefund-backups && echo {oldest} > off-pi-stamp.tmp "
                          "&& mv off-pi-stamp.tmp off-pi-stamp"], check=True, timeout=30)
    print(f"Verified private backup: {dest.name}")


if __name__ == "__main__":
    pull()
