"""Run on an isolated runner without cloud credentials or a state backend."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check_sources(root):
    if root.is_symlink() or not any(root.glob("*.tf")):
        raise ValueError("missing infrastructure sources")
    for path in root.rglob("*"):
        if path.is_symlink() or path.name == ".terraform" or ".tfstate" in path.name:
            raise ValueError("links, cached providers and state are unsupported")


def validate(root):
    check_sources(root)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP") if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp:
        env.update(TF_DATA_DIR=tmp, HOME=tmp, USERPROFILE=tmp, CHECKPOINT_DISABLE="1",
                   TF_IN_AUTOMATION="1")
        for arguments in (["fmt", "-recursive", "-check"],
                          ["init", "-backend=false", "-input=false", "-lockfile=readonly"],
                          ["validate"]):
            subprocess.run(["tofu", *arguments], cwd=root, check=True, timeout=90, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"tofu {arguments[0]} passed")


if __name__ == "__main__":
    validate(Path(sys.argv[1]))
