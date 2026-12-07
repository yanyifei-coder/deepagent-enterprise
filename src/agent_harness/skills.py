"""Tenant-scoped, read-only skill backend backed by the database.

CompositeBackend routes /skills/ here with the prefix stripped, so paths seen
by this backend look like /tenant/ or /tenant/my-skill/SKILL.md.
"""

import fnmatch
import re
from pathlib import PurePosixPath

from deepagents.backends.protocol import (
    DeleteResult,
    EditResult,
    FileData,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from .context import current_principal
from .db import SkillFile, SkillPackage, SyncSessionFactory

READ_ONLY_ERROR = "skill packages are read-only at runtime"


def _parse(path: str) -> tuple[str, str | None, str] | None:
    parts = [p for p in path.replace("\\", "/").lstrip("/").split("/") if p]
    if not parts:
        return "root", None, ""
    if parts[0] != "tenant":
        return None
    if len(parts) == 1:
        return "root", None, ""
    name = parts[1]
    return "package", name, "/".join(parts[2:])


def published_packages(db: Session, tenant_id: str) -> list[SkillPackage]:
    """Published skill packages for a tenant (shared by backend and sandbox sync)."""
    return list(db.execute(
        select(SkillPackage).where(
            SkillPackage.tenant_id == tenant_id,
            SkillPackage.status == "published",
        )
    ).scalars())


class DbSkillBackend:
    """Serves published skills for one tenant. Never writes at runtime."""

    def __init__(self, tenant_id: str | None = None):
        principal = current_principal()
        self.tenant_id = tenant_id or (principal.tenant_id if principal else "")

    def _packages(self, db: Session) -> list[SkillPackage]:
        return published_packages(db, self.tenant_id)

    def _package(self, db: Session, name: str) -> SkillPackage | None:
        return db.execute(
            select(SkillPackage).where(
                SkillPackage.tenant_id == self.tenant_id,
                SkillPackage.name == name,
                SkillPackage.status == "published",
            )
        ).scalar_one_or_none()

    def _files(self, db: Session, package: SkillPackage) -> list[SkillFile]:
        return list(db.execute(
            select(SkillFile).where(SkillFile.package_id == package.id)
        ).scalars())

    def _file(self, path: str) -> SkillFile | None:
        parsed = _parse(path)
        if not parsed or parsed[0] != "package" or not parsed[2]:
            return None
        with SyncSessionFactory() as db:
            package = self._package(db, parsed[1])
            if package is None:
                return None
            return db.execute(
                select(SkillFile).where(
                    SkillFile.package_id == package.id, SkillFile.path == parsed[2]
                )
            ).scalar_one_or_none()

    def ls(self, path: str) -> LsResult:
        parsed = _parse(path)
        if parsed is None:
            return LsResult(entries=[], error="invalid_path")
        with SyncSessionFactory() as db:
            if parsed[0] == "root":
                entries: list[FileInfo] = [
                    {"path": f"/tenant/{p.name}", "is_dir": True}
                    for p in self._packages(db)
                ]
                return LsResult(entries=entries, error=None)

            package = self._package(db, parsed[1])
            if package is None:
                return LsResult(entries=[], error="file_not_found")
            files = self._files(db, package)
            entries = [
                {"path": f"/tenant/{package.name}/{f.path}", "is_dir": False, "size": len(f.content)}
                for f in files
            ]
            dirs = {
                f"/tenant/{package.name}/{parts[0]}"
                for f in files if "/" in (parts := PurePosixPath(f.path).parts)
            }
            entries.extend({"path": d, "is_dir": True} for d in sorted(dirs))
            return LsResult(entries=entries, error=None)

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        record = self._file(file_path)
        if record is None:
            return ReadResult(
                error="file_not_found", file_data=None, total_lines=None,
                start_line=None, end_line=None, next_offset=None, no_lines_requested=False,
            )
        lines = record.content.splitlines(keepends=True)
        selected = lines[offset:offset + limit]
        total = len(lines)
        end = offset + len(selected)
        return ReadResult(
            error=None,
            file_data=FileData(content="".join(selected), encoding="utf-8"),
            total_lines=total, start_line=offset + 1, end_line=end,
            next_offset=end if end < total else None, no_lines_requested=False,
        )

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses = []
        for path in paths:
            record = self._file(path)
            responses.append(
                FileDownloadResponse(
                    path=path,
                    content=record.content.encode("utf-8") if record else None,
                    error=None if record else "file_not_found",
                )
            )
        return responses

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        base = path or "/tenant/"
        parsed = _parse(base)
        if parsed is None:
            return GlobResult(entries=[], error="invalid_path", truncated=False)
        with SyncSessionFactory() as db:
            packages = self._packages(db)
            if parsed[0] == "package":
                packages = [p for p in packages if p.name == parsed[1]]
            candidates: list[FileInfo] = []
            for package in packages:
                for record in self._files(db, package):
                    full = f"/tenant/{package.name}/{record.path}"
                    if fnmatch.fnmatch(full, pattern) or fnmatch.fnmatch(
                        full.removeprefix("/tenant/"), pattern.lstrip("/")
                    ):
                        candidates.append({"path": full, "is_dir": False})
            return GlobResult(entries=candidates, error=None, truncated=False)

    def grep(
        self, pattern: str, path: str | None = None, glob: str | None = None,
        *, max_count: int | None = None,
    ) -> GrepResult:
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            return GrepResult(error=str(exc), matches=[], truncated=False)
        with SyncSessionFactory() as db:
            packages = self._packages(db)
            matches: list[GrepMatch] = []
            for package in packages:
                for record in self._files(db, package):
                    full = f"/tenant/{package.name}/{record.path}"
                    if glob and not fnmatch.fnmatch(full, glob):
                        continue
                    for number, line in enumerate(record.content.splitlines(), start=1):
                        if regex.search(line):
                            matches.append({"path": full, "line": number, "text": line})
            truncated = max_count is not None and len(matches) > max_count
            return GrepResult(
                matches=matches[:max_count] if max_count else matches,
                error=None, truncated=truncated,
            )

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(path=None, error=READ_ONLY_ERROR)

    def edit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        return EditResult(path=None, occurrences=0, error=READ_ONLY_ERROR)

    def delete(self, path: str) -> DeleteResult:
        return DeleteResult(path=None, error=READ_ONLY_ERROR)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=path, error=READ_ONLY_ERROR) for path, _ in files]

    async def als(self, path: str) -> LsResult:
        return self.ls(path)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return self.read(file_path, offset, limit)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return self.download_files(paths)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        return self.glob(pattern, path)

    async def agrep(
        self, pattern: str, path: str | None = None, glob: str | None = None,
        *, max_count: int | None = None,
    ) -> GrepResult:
        return self.grep(pattern, path, glob, max_count=max_count)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return self.write(file_path, content)

    async def aedit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        return self.edit(file_path, old_string, new_string, replace_all)

    async def adelete(self, path: str) -> DeleteResult:
        return self.delete(path)

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return self.upload_files(files)
