from __future__ import annotations

import ctypes as C
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")


def configured_field_shape(params, rows, columns, codec, *, minimum=1, maximum=None):
    shape = params.get("field_shape")
    if "field_shape" in params and (
        not isinstance(shape, list) or not 1 <= len(shape) <= 3
        or any(type(n) is not int or n < minimum or (maximum is not None and n > maximum) for n in shape)
        or math.prod(shape) != rows * columns
    ):
        axes = f"at least {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        raise ValueError(f"{codec} field_shape must be a list of one to three integer axis lengths {axes} with product rows * columns")
    return shape


def library(root: Path, project: str, name: str) -> C.CDLL:
    installed = root / "runtime/lib" / name
    build = Path(os.environ.get("BUILD_DIR", root / "build"))
    built = build / "native/codecs" / project / name
    return C.CDLL(str(installed if installed.is_file() else built))


def bind(lib: C.CDLL, symbol: str, args, result=C.c_int):
    fn = getattr(lib, symbol)
    fn.argtypes = args
    fn.restype = result
    return fn


@dataclass(frozen=True)
class Timing:
    wall_ns: int
    cpu_ns: int


def measure(fn: Callable[..., T], *args, multithreaded=False) -> tuple[T, Timing]:
    cpu_clock = time.process_time_ns if multithreaded else time.thread_time_ns
    cpu, wall = cpu_clock(), time.perf_counter_ns()
    value = fn(*args)
    wall = time.perf_counter_ns() - wall
    return value, Timing(wall, cpu_clock() - cpu)


@dataclass(frozen=True)
class BufferResult:
    data: bytes
    timing: Timing
    buffer_bytes: int | None
    options: dict | None = None


def float_option(params, key, default, *, low=None, high=None, positive=False):
    value = params.get(key, default)
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{key} must be a finite number")
    if ((positive and value <= 0) or (low is not None and value < low)
            or (high is not None and value > high)):
        raise ValueError(f"{key} is outside the supported range")
    return float(value)


def int_option(params, key, default, low, high):
    value = params.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{key} must be an integer in [{low}, {high}]")
    return value


def require_success(status, operation):
    if status:
        raise RuntimeError(f"{operation} failed ({status})")


def pack_buffer(capacity, operation, fn, *args, execution=None, multithreaded=False, copy_stage=None):
    if capacity <= 0:
        raise ValueError(f"{operation} has no supported buffer size for this input")
    data, used = C.create_string_buffer(capacity), C.c_size_t()
    args = (*args, data, capacity, C.byref(used))
    if execution is not None:
        args = (*args, C.byref(execution))
    rc, timing = measure(fn, *args, multithreaded=multithreaded)
    require_success(rc, operation)
    if copy_stage is not None:
        size = used.value
        output, copied = measure(C.string_at, data, size)
        return BufferResult(output, timing, capacity, {"adapter_stages": ((copy_stage, copied, size, size, size),)})
    return BufferResult(data[:used.value], timing, capacity)


def copy_decoded_values(out, size, timing, capacity):
    data, copied = measure(C.string_at, out, size)
    return BufferResult(data, timing, capacity,
                        {"adapter_stages": (("copy_decoded_values", copied, size, size, size),)})


def restore_samples(fn, codec, frame, rows, *options, sample_type=C.c_double, variable_length=False):
    out, count = (sample_type * rows)(), C.c_size_t()
    rc, timing = measure(fn, frame, len(frame), *options, out, rows, C.byref(count))
    require_success(rc, f"{codec} decode")
    if not (0 < count.value <= rows if variable_length else count.value == rows):
        raise RuntimeError(f"{codec} recovered {count.value} rows; expected {rows}")
    return copy_decoded_values(out, count.value * C.sizeof(sample_type), timing, C.sizeof(out))
