"""Populate a dedicated FastEmbed cache and verify every file in the pinned snapshot."""
import argparse
import hashlib
import os
import shutil
from pathlib import Path
from huggingface_hub import snapshot_download

REVISION = "46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59"
REPOSITORY = "Qdrant/bge-small-zh-v1.5"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-snapshot", type=Path)
    args = parser.parse_args()
    cache = Path(os.environ["FASTEMBED_CACHE_PATH"]).resolve()
    model = cache / ("models--" + REPOSITORY.replace("/", "--"))
    snapshot = model / "snapshots" / REVISION
    manifest = Path(__file__).with_name("model.sha256").read_text().splitlines()
    hashes = dict(line.split("  ", 1)[::-1] for line in manifest)
    if args.from_snapshot:
        snapshot.mkdir(parents=True, exist_ok=True)
        for name in hashes:
            original = args.from_snapshot / name
            if original.resolve() != (snapshot/name).resolve():
                shutil.copyfile(original, snapshot/name)
    else:
        snapshot_download(REPOSITORY, revision=REVISION, cache_dir=cache, allow_patterns=list(hashes))
    for name, expected in hashes.items():
        if hashlib.sha256((snapshot/name).read_bytes()).hexdigest() != expected:
            raise SystemExit("Hash mismatch for " + name)
    ref = model/"refs/main"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_text(REVISION, encoding="ascii")
    print(f"Verified {len(hashes)} files at revision {REVISION}")

if __name__ == "__main__":
    main()
