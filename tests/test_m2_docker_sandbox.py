"""Integration tests for the Docker sandbox backend (skipped without Docker)."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import pytest

try:
    import docker as docker_sdk

    _docker_available = True
    try:
        docker_sdk.from_env().ping()
    except Exception:  # noqa: BLE001 - daemon not running
        _docker_available = False
except ImportError:
    _docker_available = False

pytestmark = pytest.mark.skipif(not _docker_available, reason="Docker daemon unavailable")


def make_backend():
    from agent_harness.sandbox import DockerSandboxBackend

    return DockerSandboxBackend()


def test_executes_command_in_isolated_container():
    backend = make_backend()
    result = backend.execute("python -c 'print(40 + 2)'")
    assert result.exit_code == 0
    assert "42" in result.output


def test_reports_nonzero_exit_code():
    backend = make_backend()
    result = backend.execute("exit 7")
    assert result.exit_code == 7


def test_upload_download_roundtrip():
    backend = make_backend()
    upload = backend.upload_files([("notes/a.txt", b"hello sandbox")])
    assert upload[0].error is None
    listed = backend.execute("cat /workspace/notes/a.txt")
    assert "hello sandbox" in listed.output
    downloaded = backend.download_files(["notes/a.txt"])
    assert downloaded[0].content == b"hello sandbox"


def test_containers_are_isolated():
    first = make_backend()
    second = make_backend()
    first.upload_files([("only-first.txt", b"x")])
    assert "only-first" not in second.execute("ls /workspace").output
    assert first.id != second.id
