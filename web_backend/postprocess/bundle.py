"""Freeze companion identity at enqueue time, verify each sibling before cleanup."""

from pathlib import Path

from ..integrations.sinks import Failure
from .media import companions


def snapshot(path):
    from ..integrations.service import fingerprint, source

    return {p.name: fingerprint(source(p)) for p in companions(path)}


def transfer(bundle, src, dest, sink, policy, tick):
    from ..integrations.service import fingerprint, source

    for name, expected in bundle.items():
        path = source(src.with_name(name))
        if fingerprint(path) != expected:
            raise Failure("Sidecar 在排队后变化")
        suffix = name[len(src.stem) :]
        target = Path(dest)
        remote = str(target.with_name(target.stem + suffix))
        exists = sink.size(remote) is not None
        if exists and policy == "rename_suffix":
            raise Failure("Sidecar 同名冲突，保留本地")
        if not exists or policy == "overwrite":
            task = sink.upload(
                path,
                remote,
                policy == "overwrite",
                lambda _, n: tick(src.stat().st_size, n),
            )
            if task:
                sink.wait(task)
        sink.verify(remote, path.stat().st_size)
        if fingerprint(path) != expected:
            raise Failure("Sidecar 在上传期间变化")
