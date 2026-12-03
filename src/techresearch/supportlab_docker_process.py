"""Internal bounded Docker client process shared by fixed host adapters.

Only the read and finite-mutation adapters build arguments. This helper is not
an Agent tool or a CLI command. Killing its client never cancels daemon work.
"""

import asyncio
import subprocess
import sys
from contextlib import suppress

from .supportlab_manifest import LabControlError


async def _settle(task):
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if not task.cancelled():
                cancelled = exc
        except BaseException:
            break
    try:
        result = task.result()
    except BaseException:
        if cancelled is not None:
            raise cancelled from None
        raise
    if cancelled is not None:
        raise cancelled
    return result


async def _read_limited(reader, limit, *, retain):
    size, parts = 0, []
    while True:
        part = await reader.read(min(65536, limit + 1 - size))
        if not part:
            return b"".join(parts)
        size += len(part)
        if size > limit:
            raise LabControlError("docker_response_invalid")
        if retain:
            parts.append(part)


async def _discard(reader):
    while await reader.read(65536):
        pass


async def _reap_spawn(spawned, process, readers):
    if process is None:
        try:
            process = await spawned
        except BaseException:
            return
    for task in readers:
        if not task.done():
            task.cancel()
    if readers:
        await asyncio.gather(*readers, return_exceptions=True)
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    await asyncio.gather(_discard(process.stdout), _discard(process.stderr), process.wait())


async def run_docker(arguments, *, timeout_seconds, spawn=None):
    spawn = spawn if spawn is not None else asyncio.create_subprocess_exec
    spawned, process, readers = None, None, []
    try:
        async with asyncio.timeout(timeout_seconds):
            spawned = asyncio.create_task(
                spawn(
                    "docker",
                    *arguments,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    stdin=asyncio.subprocess.DEVNULL,
                    shell=False,
                    limit=65536,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            )
            failure = None
            try:
                process = await asyncio.shield(spawned)
                readers = [
                    asyncio.create_task(_read_limited(process.stdout, 1024 * 1024, retain=True)),
                    asyncio.create_task(_read_limited(process.stderr, 8192, retain=False)),
                ]
                output, _ = await asyncio.gather(*readers)
                if await process.wait() != 0:
                    raise LabControlError("docker_unavailable")
                return output
            except BaseException as exc:
                failure = exc
                raise
            finally:
                try:
                    await _settle(asyncio.create_task(_reap_spawn(spawned, process, readers)))
                except BaseException:
                    if isinstance(failure, asyncio.CancelledError):
                        raise failure from None
                    raise
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        raise LabControlError("docker_timeout") from None
    except LabControlError:
        raise
    except Exception:
        raise LabControlError("docker_unavailable") from None
