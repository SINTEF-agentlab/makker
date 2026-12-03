"""The Python kernel: the supervisor in :mod:`.kernel` running ``server.py``."""

from __future__ import annotations

from pathlib import Path

from .config import PythonKernelConfig
from .kernel import Kernel, KernelStartupError

_SERVER_PY = Path(__file__).resolve().parent / "server.py"


class PythonKernel(Kernel):
    """A persistent Python session, with the interface of ``JuliaKernel``."""

    language = "Python"
    interrupt_error = "KeyboardInterrupt: evaluation was interrupted"
    # A crash dump lists the newest frame first and the server's own last, so the
    # quote has to reach back past those to the code's lines.
    death_tail_chars = 1500
    _config: PythonKernelConfig

    def __init__(self, config: PythonKernelConfig | None = None) -> None:
        super().__init__(config or PythonKernelConfig())

    def _describe_startup_error(
        self, summary: str, *, stderr_tail: str, log_file: Path | None
    ) -> KernelStartupError:
        return KernelStartupError(
            summary,
            language="Python",
            details={"python": self._config.python_executable},
            stderr_tail=stderr_tail,
            log_file=log_file,
        )

    def _build_launch(self, port: int) -> tuple[str, list[str], dict[str, str]]:
        cfg = self._config
        env = self._launch_env()
        # The protocol is UTF-8, whatever the machine's locale says; child Python
        # processes follow. `-u` makes each write reach the capture pipes at once.
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        return cfg.python_executable, ["-u", *cfg.extra_args, str(_SERVER_PY), str(port)], env
