"""Run on an isolated runner without cloud credentials or a state backend."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def validate(root):
    if root.is_symlink() or not any(root.glob("*.tf")):
        raise ValueError("missing infrastructure sources")
    if any(p.is_symlink() for p in root.rglob("*")):
        raise ValueError("links are unsupported")
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP") if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp:
        env.update(TF_DATA_DIR=tmp, HOME=tmp, USERPROFILE=tmp, CHECKPOINT_DISABLE="1")
        for arguments in (["fmt", "-recursive", "-check"],
                          ["init", "-backend=false", "-input=false", "-lockfile=readonly"],
                          ["validate"]):
            subprocess.run(["tofu", *arguments], cwd=root, check=True, timeout=90, env=env)


if __name__ == "__main__":
    validate(Path(sys.argv[1]))
