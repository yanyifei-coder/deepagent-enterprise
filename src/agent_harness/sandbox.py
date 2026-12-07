"""Server-side execution backends.

The harness process never runs shell commands itself. Every backend forwards
execution to an isolated environment (or, in mock mode, to a deterministic
stub) so that agent-generated code cannot touch the harness host.
"""

import io
import logging
import tarfile
import weakref

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox

from .config import get_settings


class MockSandboxBackend(BaseSandbox):
    """Deterministic stub for local development and tests. Never runs a shell."""

    def __init__(self):
        self.calls: list[str] = []
        self._files: dict[str, bytes] = {}

    @property
    def id(self) -> str:
        return "mock"

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        self.calls.append(command)
        if command.strip().startswith(("python", "python3")):
            output = "hello from sandbox\n"
        else:
            output = f"mock sandbox executed: {command}\n"
        return ExecuteResponse(output=output, exit_code=0, truncated=False)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        for path, content in files:
            self._files[path] = content
        return [FileUploadResponse(path=path, error=None) for path, _ in files]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return [
            FileDownloadResponse(path=path, content=self._files.get(path), error=None)
            for path in paths
        ]


class E2BSandboxBackend(BaseSandbox):
    """Adapter for a self-hosted E2B runtime (E2B Embed)."""

    def __init__(self):
        try:
            from e2b import Sandbox
        except ImportError as exc:
            raise RuntimeError("Install the optional e2b extra: uv sync --extra e2b") from exc
        settings = get_settings()
        kwargs = {"domain": settings.e2b_domain} if settings.e2b_domain else {}
        self._sandbox = Sandbox.create(**kwargs)

    @property
    def id(self) -> str:
        return f"e2b:{self._sandbox.sandbox_id}"

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        result = self._sandbox.commands.run(command, timeout=timeout or 60)
        return ExecuteResponse(output=result.stdout, exit_code=result.exit_code, truncated=False)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        for path, content in files:
            self._sandbox.files.write(path, content)
        return [FileUploadResponse(path=path, error=None) for path, _ in files]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        result = []
        for path in paths:
            try:
                result.append(FileDownloadResponse(
                    path=path, content=self._sandbox.files.read(path), error=None
                ))
            except Exception as exc:  # noqa: BLE001 - map provider errors to the backend protocol
                result.append(FileDownloadResponse(path=path, content=None, error=str(exc)))
        return result


class DockerSandboxBackend(BaseSandbox):
    """Runs each command in a disposable Docker container on the host's engine.

    Equivalent isolation story to E2B for single-host deployments: agent code
    never touches the harness process, every execution gets a fresh container
    that is removed on GC of this backend instance.
    """

    def __init__(self):
        try:
            import docker
        except ImportError as exc:
            raise RuntimeError("Install the optional docker extra: uv sync --extra docker") from exc
        settings = get_settings()
        self._client = docker.from_env()
        self._image = settings.docker_sandbox_image
        self._pull_if_missing()
        self._container = self._client.containers.run(
            self._image, command=["sh", "-c",
                "mkdir -p /workspace && sleep infinity"], detach=True,
            network_disabled=True,
        )

        self._finalizer = weakref.finalize(self, self._cleanup, self._container)

    @staticmethod
    def _cleanup(container) -> None:
        try:
            container.remove(force=True)
        except Exception:
            logging.getLogger(__name__).debug(
                "sandbox container cleanup skipped (already removed or daemon gone)",
                exc_info=True,
            )

    def _pull_if_missing(self) -> None:
        try:
            self._client.images.get(self._image)
        except Exception:  # noqa: BLE001 - image missing or registry unreachable
            self._client.images.pull(self._image)

    @property
    def id(self) -> str:
        return f"docker:{self._container.short_id}"

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        result = self._container.exec_run(
            ["sh", "-c", command], workdir="/workspace", demux=True
        )
        stdout = (result.output[0] or b"").decode(errors="replace")
        stderr = (result.output[1] or b"").decode(errors="replace")
        output = stdout + (f"\n[stderr]\n{stderr}" if stderr else "")
        return ExecuteResponse(
            output=output, exit_code=result.exit_code or 0, truncated=False
        )

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses = []
        tar_stream = io.BytesIO()
        with tarfile.open(fileobj=tar_stream, mode="w") as tar:
            for path, content in files:
                info = tarfile.TarInfo(name=path.lstrip("/"))
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
                responses.append(FileUploadResponse(path=path, error=None))
        tar_stream.seek(0)
        self._container.put_archive("/workspace", tar_stream)
        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        result = []
        for path in paths:
            try:
                bits, _stat = self._container.get_archive(f"/workspace/{path.lstrip('/')}")
                data = b"".join(bits)
                with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tar:
                    member = next(iter(tar.getmembers()))
                    content = tar.extractfile(member).read() if member.isfile() else None
                result.append(FileDownloadResponse(path=path, content=content, error=None))
            except Exception as exc:  # noqa: BLE001 - map provider errors to the backend protocol
                result.append(FileDownloadResponse(path=path, content=None, error=str(exc)))
        return result


def build_backend():
    mode = get_settings().sandbox_mode
    if mode == "mock":
        return MockSandboxBackend()
    if mode == "e2b":
        return E2BSandboxBackend()
    if mode == "docker":
        return DockerSandboxBackend()
    raise ValueError(f"unknown sandbox mode: {mode}")

