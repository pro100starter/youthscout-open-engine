"""Resource-limited PDF text extraction worker.

This file is invoked directly with an isolated Python interpreter. It deliberately
has no imports from the application package so resource limits are installed
before pypdf is imported.
"""

import contextlib
import os
import resource
import sys

# Imports under RLIMIT_FSIZE must not truncate shared dependency caches.
sys.dont_write_bytecode = True
from io import BytesIO
from typing import NoReturn


class WorkerError(Exception):
    pass


def _fail(message: str) -> NoReturn:
    sys.stderr.write(message[:300])
    raise SystemExit(2)


def _set_limits(address_space: int, cpu_seconds: int, output_bytes: int) -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (address_space, address_space))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (output_bytes, output_bytes))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))


def _object_count(reader) -> int:
    xref_count = sum(len(entries) for entries in reader.xref.values())
    object_stream_count = len(reader.xref_objStm)
    return xref_count + object_stream_count


def main() -> int:
    if len(sys.argv) != 7:
        _fail("invalid PDF worker configuration")
    try:
        max_pages, max_text, max_objects, max_decoded, memory_limit, cpu_limit = map(int, sys.argv[1:])
        if min(max_pages, max_text, max_objects, max_decoded, memory_limit, cpu_limit) <= 0:
            raise ValueError
    except ValueError:
        _fail("invalid PDF worker configuration")

    _set_limits(memory_limit, cpu_limit, max_text * 4 + 4096)

    try:
        # Suppress parser diagnostics so hostile input cannot amplify the
        # parent's bounded stderr pipe. Only our short protocol errors escape.
        with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stderr(sink):
            from pypdf import PdfReader

            raw = sys.stdin.buffer.read(1_000_001)
            if len(raw) > 1_000_000:
                raise WorkerError("PDF exceeds input byte limit")
            if not raw.startswith(b"%PDF"):
                raise WorkerError("invalid PDF document")

            reader = PdfReader(BytesIO(raw), strict=False)
            if _object_count(reader) > max_objects:
                raise WorkerError("PDF exceeds object limit")
            if len(reader.pages) > max_pages:
                raise WorkerError("PDF exceeds page limit")

            parts: list[str] = []
            text_chars = 0
            text_bytes = 0
            decoded_bytes = 0
            for page in reader.pages:
                contents = page.get_contents()
                if contents is not None:
                    decoded_bytes += len(contents.get_data())
                    if decoded_bytes > max_decoded:
                        raise WorkerError("PDF exceeds decoded byte limit")
                text = page.extract_text() or ""
                text_chars += len(text)
                text_bytes += len(text.encode("utf-8"))
                if text_chars > max_text or text_bytes > max_text * 4:
                    raise WorkerError("PDF extracted text exceeds limit")
                parts.append(text)
                if _object_count(reader) + len(reader.resolved_objects) > max_objects:
                    raise WorkerError("PDF exceeds object limit")

            normalized = " ".join(" ".join(parts).split())
            encoded = normalized.encode("utf-8")
            if len(normalized) > max_text or len(encoded) > max_text * 4:
                raise WorkerError("PDF extracted text exceeds limit")
            sys.stdout.buffer.write(encoded)
            return 0
    except WorkerError as exc:
        _fail(str(exc))
    except (MemoryError, OSError):
        _fail("PDF extraction exceeded resource limit")
    except BaseException:
        _fail("invalid PDF document")


if __name__ == "__main__":
    raise SystemExit(main())
