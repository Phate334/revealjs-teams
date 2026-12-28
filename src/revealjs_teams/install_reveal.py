import hashlib
import sys
import tarfile
from pathlib import Path

from revealjs_teams import config


def main():
    archive = Path(sys.argv[1])
    if (
        hashlib.sha256(archive.read_bytes()).hexdigest()
        != "359b575dd51bbda32f89b2fd4c7dc46ad7389a805572158916c29252f7a27333"
    ):
        raise SystemExit("Expected reveal.js 5.2.1 npm archive")
    with tarfile.open(archive) as bundle:
        for member in bundle:
            if member.isfile() and member.name.startswith(
                ("package/dist/", "package/plugin/", "package/LICENSE")
            ):
                path = config.VENDOR / member.name.removeprefix("package/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bundle.extractfile(member).read())


if __name__ == "__main__":
    main()
