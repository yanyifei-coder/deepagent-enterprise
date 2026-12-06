"""Server-side execution backends.

The harness process never runs shell commands itself. Every backend forwards
execution to an isolated environment (or, in mock mode, to a deterministic
stub) so that agent-generated code cannot touch the harness host.
"""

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


def build_backend():
    mode = get_settings().sandbox_mode
    if mode == "mock":
        return MockSandboxBackend()
    if mode == "e2b":
        return E2BSandboxBackend()
    raise ValueError(f"unknown sandbox mode: {mode}")
