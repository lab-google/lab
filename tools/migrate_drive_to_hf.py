"""One-way, resumable read-only migration. Never write to or delete from Drive.

Retain the newest relational database, its referenced source bodies and pending
semantic batches. Archive streaming avoids materializing full daily backups.
No normal workflow uses the legacy Drive credentials.
"""
import argparse
import configparser
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from tools.hf_storage import (Bucket, DB, MANIFEST, RAW_NAME, SHA, activate,
    db_hashes, evidence_path, evidence_upload, file_hash, imported_batches,
    manifest, publish_database, put_json, read_json, restore_database,
    scratch, validate_sqlite, verified_put)

LEGACY_BATCH = re.compile(r"semantic-batches/([0-9]+-[0-9]+)/(?:input-[0-9]+\.json|output-[0-9]+\.json|complete\.json)")
RUN_ARCHIVE = re.compile(r"runs/[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]+-[0-9]+/run\.tar\.gz")
PROGRESS = "migration/drive.json"


class Drive:
    def __init__(self, directory):
        self.config = Path(directory) / "drive.conf"
        conf = configparser.ConfigParser(interpolation=None)
        conf.read_string(os.environ["LAB_DRIVE_RCLONE_CONFIG"])
        if conf.sections() != ["labdrive"] or conf["labdrive"].get("type") != "drive":
            raise ValueError("Invalid legacy configuration")
        section = conf["labdrive"]
        if section.get("team_drive") or section.get("service_account_file"):
            raise ValueError("Invalid legacy configuration")
        if section.get("service_account_credentials"):
            sa = Path(directory) / "sa.json"
            sa.write_text(section.pop("service_account_credentials"))
            section["service_account_file"] = str(sa)
        with self.config.open("w") as f:
            conf.write(f)
        folder = os.environ["LAB_DRIVE_FOLDER_ID"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", folder):
            raise ValueError("Invalid legacy folder")
        self.base = ["rclone", "--config", str(self.config), "--drive-root-folder-id", folder,
                     "--log-level", "ERROR", "--retries", "3"]

    def list(self):
        r = subprocess.run(self.base + ["lsf", "labdrive:", "--recursive", "--files-only"],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        return set(r.stdout.splitlines())

    def download(self, remote, local):
        # cat is read-only against the remote and cannot accidentally write Drive.
        with open(local, "wb") as out:
            subprocess.run(self.base + ["cat", "labdrive:" + remote], stdout=out,
                           stderr=subprocess.DEVNULL, check=True)

    def extract(self, remote, wanted, directory):
        """Stream all members and extract only hash-addressed required bodies."""
        found = []
        with subprocess.Popen(self.base + ["cat", "labdrive:" + remote], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                with tarfile.open(fileobj=proc.stdout, mode="r|gz") as tar:
                    for member in tar:
                        match = RAW_NAME.fullmatch(Path(member.name).name)
                        if not member.isfile() or not match or match[1] not in wanted:
                            continue
                        dest = Path(directory) / Path(member.name).name
                        if dest.exists():
                            continue
                        with tar.extractfile(member) as src, dest.open("wb") as out:
                            shutil.copyfileobj(src, out)
                        if file_hash(dest, decompress=dest.suffix == ".gz") != match[1]:
                            raise ValueError("Legacy evidence checksum mismatch")
                        found.append(dest)
                # Drain bytes after tar end so rclone can verify transport completion.
                while proc.stdout.read(1024 * 1024):
                    pass
                if proc.wait():
                    raise ValueError("Legacy archive transfer failed")
            finally:
                if proc.poll() is None:
                    proc.terminate()
        return found


def initial_database(drive, bucket, paths, tmp):
    if manifest(bucket):
        restore_database(bucket)
        return
    if "database/manifest.json" not in paths:
        raise ValueError("Legacy database manifest missing; refusing empty initialization")
    mfile = tmp / "manifest.json"
    drive.download("database/manifest.json", mfile)
    m = json.loads(mfile.read_bytes())
    if not re.fullmatch(r"[0-9]+-[0-9]+", m["version"]) or not SHA.fullmatch(m["sha256"]):
        raise ValueError("Invalid legacy manifest")
    archive = tmp / "db.gz"
    drive.download("database/versions/" + m["version"] + ".sqlite.gz", archive)
    if file_hash(archive) != m["sha256"]:
        raise ValueError("Legacy database checksum mismatch")
    DB.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=DB.parent, delete=False) as stage:
        name = Path(stage.name)
        try:
            with gzip.open(archive, "rb") as src:
                shutil.copyfileobj(src, stage)
            stage.flush()
            validate_sqlite(name)
            activate(name)
        finally:
            name.unlink(missing_ok=True)
    publish_database(bucket, allow_initial=True)


def migrate(limit):
    os.umask(0o077)
    with scratch() as t:
        tmp = Path(t)
        bucket = Bucket(create=True)
        progress = read_json(bucket, PROGRESS) or {"processed": [], "complete": False}
        if progress.get("complete") and progress.get("state_copied"):
            print("Legacy migration scan already complete; Drive not accessed")
            return
        drive = Drive(tmp)
        paths = drive.list()
        initial_database(drive, bucket, paths, tmp)
        if not progress.get("state_copied"):
            old = "state/latest/catalog.json"
            if old in paths and "state/catalog.json" not in bucket.existing(["state/catalog.json"]):
                f = tmp / "catalog.json"
                drive.download(old, f)
                json.loads(f.read_bytes())
                verified_put(bucket, "state/catalog.json", f)
            done = imported_batches()
            pending = [p for p in paths if (m := LEGACY_BATCH.fullmatch(p)) and m[1] not in done]
            exists = bucket.existing(pending)
            for p in sorted(set(pending) - exists):
                f = tmp / "batch.json"
                drive.download(p, f)
                json.loads(f.read_bytes())
                verified_put(bucket, p, f, immutable=True)
            progress["state_copied"] = True
            put_json(bucket, PROGRESS, progress)
        wanted = db_hashes()
        existing = bucket.existing([evidence_path(h) for h in wanted])
        wanted = {h for h in wanted if evidence_path(h) not in existing}
        archives = sorted({p for p in paths if RUN_ARCHIVE.fullmatch(p)} - set(progress["processed"]), reverse=True)
        for i, path in enumerate(archives):
            if not wanted or (limit and i >= limit):
                break
            with tempfile.TemporaryDirectory(dir=tmp) as d:
                files = drive.extract(path, wanted, d)
                evidence_upload(bucket, files, wanted)
                wanted -= {RAW_NAME.fullmatch(f.name)[1] for f in files}
            progress["processed"].append(path)
            progress["remaining"] = len(wanted)
            put_json(bucket, PROGRESS, progress)
            print("Legacy archives scanned:", len(progress["processed"]), "unresolved reference hashes:", len(wanted))
        progress["remaining"] = len(wanted)
        progress["complete"] = not wanted or set(archives).issubset(progress["processed"])
        # A document can link to a digest that was generated by a parser rather
        # than a file. Never claim unmatched raw evidence was restored.
        progress["unresolved_sha256"] = sorted(wanted) if progress["complete"] else []
        put_json(bucket, PROGRESS, progress)
        print("HF migration scan complete:", progress["complete"], "unresolved hashes:", len(wanted))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--max-archives", default=5, type=int)
    args = p.parse_args()
    if args.max_archives < 0:
        raise SystemExit("Invalid archive limit")
    try:
        migrate(args.max_archives)
    except Exception as e:
        print("Migration failed:", type(e).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
