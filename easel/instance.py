"""An installation opts into a private workspace via one untracked link.

Resolve relative to the installation, including for tools started by the Hermes
daemon. A missing target must not silently start a second, empty instance.
"""
from pathlib import Path


def data_root(root: Path) -> Path:
    link = root / ".easel-workspace"
    if not link.is_symlink():
        if link.exists():
            raise RuntimeError(".easel-workspace 应为指向业务目录的链接")
        return root
    target = link.resolve(strict=True)
    if not target.is_dir() or not (target / ".easel-instance").is_file():
        raise RuntimeError("Easel 工作空间未就绪，请核对 .easel-workspace")
    return target
