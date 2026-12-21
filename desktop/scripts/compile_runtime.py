"""Run under the staged interpreter so tracing and bytecode match the shipped Python."""

import sys
from pathlib import Path


def compile_startup(backend: Path, site: Path) -> int:
    sys.path[:0] = [str(backend), str(site)]
    import uvicorn

    import server.app

    if not Path(uvicorn.__file__).is_relative_to(site) or not Path(server.app.__file__).is_relative_to(backend):
        raise RuntimeError("Startup imports escaped the staged runtime")
    hot = {
        Path(source)
        for module in tuple(sys.modules.values())
        if isinstance(source := getattr(module, "__file__", None), str)
        and source.endswith(".py")
        and Path(source).is_relative_to(site)
        and Path(source).is_file()
    }

    import py_compile

    # The runtime is immutable. Installer timestamp changes must not invalidate its caches.
    def compile_source(path: Path, base: Path) -> None:
        py_compile.compile(
            str(path),
            dfile=path.relative_to(base).as_posix(),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )

    for path in hot:
        compile_source(path, site)
    for package in ("lib", "server"):
        for path in (backend / package).rglob("*.py"):
            compile_source(path, backend)
    return len(hot)


if __name__ == "__main__":
    print(compile_startup(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
