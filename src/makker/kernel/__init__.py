"""Supervised, persistent code sessions with live output and interrupt.

A self-contained package (the standard library and ``psutil``): a ``Kernel`` spawns and
supervises one process, streams its output live, and evaluates code over a
framed control channel. ``JuliaKernel`` and ``PythonKernel`` are the two
languages it runs.
"""

from .config import KernelConfig, LaunchConfig, PythonKernelConfig
from .kernel import JuliaKernel, JuliaStartupError, Kernel, KernelStartupError
from .python import PythonKernel
from .result import EvalResult, OnChunk, OutputChunk

__all__ = [
    "EvalResult",
    "JuliaKernel",
    "JuliaStartupError",
    "Kernel",
    "KernelConfig",
    "KernelStartupError",
    "LaunchConfig",
    "OnChunk",
    "OutputChunk",
    "PythonKernel",
    "PythonKernelConfig",
]
