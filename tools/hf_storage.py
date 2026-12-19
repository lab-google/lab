"""Private HF Bucket: mutable database, content-addressed evidence, bounded handoffs.

The only durable database is the manifest-selected snapshot. A new snapshot is
read-back verified before publication; the previous one is removed only after
the new manifest is verified. Never log tokens or private remote identifiers.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

DB = Path("state/lab.sqlite")
RAW = Path("out/raw")
MANIFEST = "database/manifest.json"
SHA = re.compile(r"[0-9a-f]{64}")
BATCH = re.compile(r"[0-9]+-[0-9]+")
SNAPSHOT = re.compile(r"database/snapshots/[0-9a-f]{64}\.sqlite\.zst")
RAW_NAME = re.compile(r"([0-9a-f]{64})\.(gz|html)")
SCOPES = {"database", "validation", "supplement"}
CHUNK = 1024 * 1024


def file_hash(path, *, decompress=False):
    h = hashlib.sha256()
    with (gzip.open(path, "rb") if decompress else open(path, "rb")) as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def scratch():
    return tempfile.TemporaryDirectory(prefix="lab-hf-", dir=os.environ.get("RUNNER_TEMP"))


class Bucket:
    def __init__(self, *, create=False):
        from huggingface_hub import HfApi
        token = os.environ.get("LAB_HF_TOKEN") or os.environ.get("HF_TOKEN")
        if not token:
            raise ValueError("HF authorization secret is absent")
        self.api = HfApi(token=token)
        self.id = os.environ.get("LAB_HF_BUCKET") or self.api.whoami()["name"] + "/lab"
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.id):
            raise ValueError("Invalid HF bucket configuration")
        if create:
            self.api.create_bucket(self.id, private=True, exist_ok=True)
        if self.api.bucket_info(self.id).private is not True:
            raise ValueError("LAB storage must be private")

    def existing(self, paths):
        return {x.path for x in self.api.get_bucket_paths_info(self.id, paths)} if paths else set()

    def list(self, prefix):
        # Listing a missing prefix is not treated as an empty successful listing
        # unless the parent listing actually confirms it does not exist.
        parent = None
        for part in prefix.split("/"):
            child = f"{parent}/{part}" if parent else part
            entries = self.api.list_bucket_tree(self.id, prefix=parent, recursive=False)
            if not any(x.path == child for x in entries):
                return []
            parent = child
        return [x.path for x in self.api.list_bucket_tree(self.id, prefix=prefix, recursive=True)
                if x.type == "file"]

    def get(self, path, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.api.download_bucket_files(self.id, [(path, dest)], raise_on_missing_files=True)

    def put(self, path, source):
        self.api.batch_bucket_files(self.id, add=[(source, path)])

    def delete(self, paths):
        for i in range(0, len(paths), 100):
            self.api.batch_bucket_files(self.id, delete=paths[i:i+100])


def read_json(bucket, path):
    if path not in bucket.existing([path]):
        return None
    with scratch() as t:
        f = Path(t) / "value"
        bucket.get(path, f)
        return json.loads(f.read_bytes())


def verified_put(bucket, path, source, *, immutable=False, skip_equal=True):
    source = Path(source)
    digest = file_hash(source)
    with scratch() as t:
        verify = Path(t) / "readback"
        if path in bucket.existing([path]):
            if immutable or skip_equal:
                bucket.get(path, verify)
                if file_hash(verify) == digest:
                    return False
                if immutable:
                    raise ValueError("Immutable file collision")
        bucket.put(path, source)
        bucket.get(path, verify)
        if file_hash(verify) != digest:
            raise ValueError("HF readback mismatch")
    return True


def put_json(bucket, path, obj):
    with scratch() as t:
        f = Path(t) / "value"
        f.write_bytes(json_bytes(obj))
        return verified_put(bucket, path, f)


def validate_sqlite(path):
    required = {
        "sources": {"id", "url", "domain", "license", "updated_at", "status"},
        "documents": {"id", "source_id", "external_id", "sha256", "raw_sha256",
                      "fetched_at", "system_to", "valid_from", "valid_to", "metadata"},
        "document_sections": {"id", "document_id", "locator", "text"},
        "solver_results": {"id", "run_id", "status", "model", "details"},
    }
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as c:
        for table, columns in required.items():
            if not columns <= {r[1] for r in c.execute("SELECT * FROM pragma_table_info(?)", (table,))}:
                raise ValueError("Restored snapshot is not a valid LAB database")
        if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or c.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Restored snapshot is not a valid LAB database")


def activate(path, dest=DB):
    dest = Path(dest)
    if any(Path(str(dest) + x).exists() for x in ("-wal", "-journal", "-shm")):
        raise ValueError("Existing database has an active journal; prior file retained")
    validate_sqlite(path)
    os.replace(path, dest)


def manifest(bucket):
    m = read_json(bucket, MANIFEST)
    if m is None:
        return None
    if (m.get("format") != 1 or not SHA.fullmatch(m.get("sha256", ""))
            or not SHA.fullmatch(m.get("compressed_sha256", ""))
            or m.get("path") != "database/snapshots/" + m["sha256"] + ".sqlite.zst"):
        raise ValueError("Invalid HF database manifest")
    return m


def restore_database(bucket, dest=DB):
    import zstandard as zstd
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # A reader may race with the single writer retiring its old snapshot.
    for attempt in range(3):
        m = manifest(bucket)
        if m is None:
            raise ValueError("HF database has not been migrated; refusing empty initialization")
        with scratch() as t:
            archive = Path(t) / "db.zst"
            try:
                bucket.get(m["path"], archive)
            except Exception:
                if attempt < 2 and manifest(bucket) != m:
                    continue
                raise
            if file_hash(archive) != m["compressed_sha256"]:
                raise ValueError("Snapshot checksum mismatch")
            fd, name = tempfile.mkstemp(prefix=".lab-restore.", dir=dest.parent)
            os.close(fd)
            staging = Path(name)
            try:
                with archive.open("rb") as a, staging.open("wb") as b:
                    zstd.ZstdDecompressor().copy_stream(a, b)
                if file_hash(staging) != m["sha256"]:
                    raise ValueError("Database checksum mismatch")
                activate(staging, dest)
            finally:
                staging.unlink(missing_ok=True)
        print("HF database restored and verified")
        return
    raise ValueError("Concurrent snapshot update; retry restore")


def publish_database(bucket, path=DB, *, allow_initial=False):
    import zstandard as zstd
    previous = manifest(bucket)
    if previous is None and not allow_initial:
        raise ValueError("HF database has not been migrated")
    with sqlite3.connect(path) as c:
        if c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
            raise ValueError("Database checkpoint busy")
    validate_sqlite(path)
    h = file_hash(path)
    if previous and previous["sha256"] == h:
        print("Database unchanged; no upload")
        return False
    with scratch() as t:
        archive = Path(t) / "lab.sqlite.zst"
        with Path(path).open("rb") as a, archive.open("wb") as b:
            zstd.ZstdCompressor(level=10, write_checksum=True).copy_stream(a, b)
        remote = "database/snapshots/" + h + ".sqlite.zst"
        verified_put(bucket, remote, archive, immutable=True)
        m = {"format": 1, "path": remote, "sha256": h, "compressed_sha256": file_hash(archive)}
        put_json(bucket, MANIFEST, m)
        if manifest(bucket) != m:
            raise ValueError("Database manifest readback mismatch")
    # No daily snapshots. All obsolete staging objects can now be retired.
    stale = [p for p in bucket.list("database/snapshots") if SNAPSHOT.fullmatch(p) and p != remote]
    if stale:
        bucket.delete(stale)
    print("HF database published and verified; obsolete snapshots retired:", len(stale))
    return True


def db_hashes(path=DB):
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True) as c:
        return {h for h, in c.execute("SELECT DISTINCT raw_sha256 FROM documents")
                if isinstance(h, str) and SHA.fullmatch(h)}


def evidence_path(h):
    if not SHA.fullmatch(h):
        raise ValueError("Invalid evidence SHA-256")
    return f"evidence/{h[:2]}/{h}.gz"


def evidence_upload(bucket, candidates, referenced):
    # Only byte-verified, referenced bodies; one object per original SHA-256,
    # irrespective of gzip compression version, source URL or run date.
    chosen = {}
    for f in candidates:
        match = RAW_NAME.fullmatch(f.name)
        if match and match[1] in referenced:
            chosen.setdefault(match[1], f)
    paths = {h: evidence_path(h) for h in chosen}
    existing = bucket.existing(list(paths.values()))
    written = 0
    for h, f in sorted(chosen.items()):
        if paths[h] in existing:
            continue
        if file_hash(f, decompress=f.suffix == ".gz") != h:
            raise ValueError("Source evidence checksum mismatch")
        with scratch() as t:
            source = f
            if f.suffix == ".html":
                source = Path(t) / (h + ".gz")
                with f.open("rb") as a, gzip.GzipFile(filename=str(source), mode="wb", mtime=0) as b:
                    for block in iter(lambda: a.read(CHUNK), b""):
                        b.write(block)
            verified_put(bucket, paths[h], source)
        written += 1
    return written


def restore_evidence(bucket, hashes, directory=RAW):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = {h: evidence_path(h) for h in hashes}
    present = bucket.existing(list(paths.values()))
    missing = set()
    for h, remote in paths.items():
        local = directory / (h + ".gz")
        if local.is_file() and file_hash(local, decompress=True) == h:
            continue
        if remote not in present:
            missing.add(h)
            continue
        fd, name = tempfile.mkstemp(prefix=".evidence-", dir=directory)
        os.close(fd)
        temp = Path(name)
        try:
            bucket.get(remote, temp)
            if file_hash(temp, decompress=True) != h:
                raise ValueError("HF evidence checksum mismatch")
            os.replace(temp, local)
        finally:
            temp.unlink(missing_ok=True)
    return missing


def prepare(bucket):
    if manifest(bucket) is None or not (read_json(bucket, "migration/drive.json") or {}).get("state_copied"):
        raise ValueError("HF migration required before normal workflows")
    if "state/catalog.json" in bucket.existing(["state/catalog.json"]):
        bucket.get("state/catalog.json", "state/catalog.json")
    print("Private HF storage verified")


def publish_outputs(bucket, scope, *, success=True, reports_only=False):
    if scope not in SCOPES:
        raise ValueError("Invalid output scope")
    out = Path("out")
    if not out.is_dir():
        raise ValueError("No output directory")
    if scope == "database" and not reports_only:
        if success:
            n = evidence_upload(bucket, out.rglob("*"), db_hashes())
            print("New unique database evidence objects:", n)
        return
    # Do not archive failed output or update the latest report with a failed run.
    if not success:
        return
    # Standalone checks have no persistent relational database. Keep their latest
    # structured products and current evidence only, not their run/log archives.
    prefix = "latest/" + scope
    new_paths = set()
    for f in sorted(out.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(out)
        if RAW_NAME.fullmatch(f.name):
            if scope == "database":
                continue
            if file_hash(f, decompress=f.suffix == ".gz") != RAW_NAME.fullmatch(f.name)[1]:
                raise ValueError("Standalone evidence checksum mismatch")
        elif f.suffix not in (".json", ".md") or "raw" in rel.parts:
            continue
        key = prefix + "/" + rel.as_posix()
        new_paths.add(key)
        verified_put(bucket, key, f)
    old = [p for p in bucket.list(prefix) if p not in new_paths]
    if old:
        bucket.delete(old)
    if scope == "validation" and Path("state/catalog.json").is_file():
        verified_put(bucket, "state/catalog.json", Path("state/catalog.json"))
    print("Latest structured output updated; no run archive")


def imported_batches(path=DB):
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True) as c:
        if not c.execute("SELECT 1 FROM sqlite_schema WHERE name='semantic_batch_imports'").fetchone():
            return set()
        return {r[0] for r in c.execute("SELECT batch_id FROM semantic_batch_imports")}


def batch_files(bucket):
    result = {}
    for p in bucket.list("semantic-batches"):
        parts = p.split("/")
        if len(parts) == 3 and BATCH.fullmatch(parts[1]):
            result.setdefault(parts[1], set()).add(parts[2])
    return result


def collect_ready(bucket):
    done = imported_batches()
    count = 0
    for key, files in sorted(batch_files(bucket).items(), key=lambda x: tuple(map(int, x[0].split("-")))):
        if key in done:
            continue
        inputs = {f"input-{i}.json" for i in range(12)}
        outputs = {f"output-{i}.json" for i in range(12)}
        if not inputs <= files or not (outputs <= files or "complete.json" in files):
            continue
        target = Path("batch/inbox") / key
        for f in sorted(files & (inputs | outputs | {"complete.json"})):
            bucket.get(f"semantic-batches/{key}/{f}", target / f)
        count += 1
        if count == 4:
            break
    print("Ready semantic batches downloaded:", count)


def prune_imported(bucket):
    # Called only after a verified, published database containing the ledger.
    done = imported_batches()
    paths = [f"semantic-batches/{key}/{name}" for key, files in batch_files(bucket).items()
             if key in done for name in files]
    if paths:
        bucket.delete(paths)


def semantic(bucket, op, arg):
    run = os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
    if not BATCH.fullmatch(run):
        raise ValueError("Invalid run ID")
    base = "semantic-batches/" + run
    if op in ("send-input", "send-output", "get-input", "get-output"):
        if not re.fullmatch(r"(?:[0-9]|1[0-4])", arg):
            raise ValueError("Invalid worker slot")
        name = op.split("-", 1)[1] + "-" + arg + ".json"
        path = Path("batch") / name
        if op.startswith("send"):
            verified_put(bucket, base + "/" + name, path, immutable=True)
        else:
            bucket.get(base + "/" + name, path)
    elif op == "complete":
        if arg not in ("success", "failure", "cancelled", "skipped"):
            raise ValueError("Invalid worker result")
        with scratch() as t:
            f = Path(t) / "complete.json"
            f.write_bytes(json_bytes({"run": run, "workers": 12, "worker_result": arg}))
            verified_put(bucket, base + "/complete.json", f, immutable=True)
    else:
        raise ValueError("Invalid semantic operation")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=("prepare", "publish", "restore", "publish-db", "collect-ready",
                                       "prune-imported", "semantic", "restore-evidence"))
    p.add_argument("args", nargs="*")
    p.add_argument("--raw-dir", default=str(RAW))
    p.add_argument("--allow-missing", action="store_true")
    a = p.parse_args()
    try:
        bucket = Bucket()
        if a.command == "prepare":
            prepare(bucket)
        elif a.command == "publish":
            publish_outputs(bucket, a.args[0], success=os.environ.get("COLLECT_OUTCOME") == "success")
        elif a.command == "restore":
            restore_database(bucket)
        elif a.command == "publish-db":
            publish_database(bucket)
            prune_imported(bucket)
            if Path("out").is_dir():
                publish_outputs(bucket, "database", reports_only=True)
        elif a.command == "collect-ready":
            collect_ready(bucket)
        elif a.command == "prune-imported":
            prune_imported(bucket)
        elif a.command == "semantic":
            semantic(bucket, *a.args)
        elif a.command == "restore-evidence":
            missing = restore_evidence(bucket, set(a.args) if a.args else db_hashes(), a.raw_dir)
            print("Unavailable evidence objects:", len(missing))
            if missing and not a.allow_missing:
                raise ValueError("Requested evidence unavailable")
    except Exception as e:
        # Exception strings from the SDK could contain private paths or URLs.
        print("LAB HF storage failed:", type(e).__name__, file=__import__("sys").stderr)
        if isinstance(e, ValueError) and e.args and isinstance(e.args[0], str) and e.args[0].startswith(("HF database has not", "HF authorization secret", "HF migration required", "LAB storage must")):
            print(e.args[0], file=__import__("sys").stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
