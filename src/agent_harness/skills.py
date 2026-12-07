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

READ_ONLY_ERROR = "shared skill packages are read-only at runtime"

LAYERS = ("shared", "personal")


def _parse(path: str) -> tuple[str, str | None, str] | None:
    """Parse a routed path. CompositeBackend strips '/skills/<layer>/', so this
    backend sees '/demo-skill/SKILL.md'; layer is decided by the backend type."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if not parts:
        return "root", None, ""
    if len(parts) < 2:
        return "root", None, ""
    name = parts[0]
    return "package", name, "/".join(parts[1:])


def published_packages(db: Session, tenant_id: str, owner_user_id: str | None = None) -> list[SkillPackage]:
    """Published skill packages for a tenant, optionally one user's personal layer.

    owner_user_id=None returns the shared layer (owner_user_id IS NULL);
    a user id returns that user's personal packages.
    """
    query = select(SkillPackage).where(
        SkillPackage.tenant_id == tenant_id,
        SkillPackage.status == "published",
    )
    if owner_user_id is None:
        query = query.where(SkillPackage.owner_user_id.is_(None))
    else:
        query = query.where(SkillPackage.owner_user_id == owner_user_id)
    return list(db.execute(query).scalars())


class DbSkillBackend:
    """Serves published skills for one layer. Never writes at runtime.

    layer="shared" serves the tenant-wide curated library (owner IS NULL);
    layer="personal" serves one user's own packages.
    """

    def __init__(self, tenant_id: str | None = None, layer: str = "shared",
                 owner_user_id: str | None = None):
        principal = current_principal()
        self.tenant_id = tenant_id or (principal.tenant_id if principal else "")
        self.layer = layer
        self.owner_user_id = owner_user_id or (
            principal.user_id if principal and layer == "personal" else None
        )

    def _packages(self, db: Session) -> list[SkillPackage]:
        owner = None if self.layer == "shared" else self.owner_user_id
        return published_packages(db, self.tenant_id, owner)

    def _package(self, db: Session, name: str) -> SkillPackage | None:
        owner = None if self.layer == "shared" else self.owner_user_id
        query = select(SkillPackage).where(
            SkillPackage.tenant_id == self.tenant_id,
            SkillPackage.name == name,
            SkillPackage.status == "published",
        )
        query = (
            query.where(SkillPackage.owner_user_id.is_(None))
            if owner is None
            else query.where(SkillPackage.owner_user_id == owner)
        )
        return db.execute(query).scalar_one_or_none()

    def _files(self, db: Session, package: SkillPackage) -> list[SkillFile]:
        return list(db.execute(
            select(SkillFile).where(SkillFile.package_id == package.id)
        ).scalars())

    def _file(self, path: str) -> SkillFile | None:
        parsed = _parse(path)
        if not parsed or parsed[0] != "package" or not parsed[2]:
            return None
        with SyncSessionFactory() as db:
            # Personal layer reads any status (own drafts visible to owner);
            # shared layer requires published.
            if self.layer == "personal":
                package = self._package_any_status(db, parsed[1])
            else:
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
                    {"path": f"/{p.name}", "is_dir": True}
                    for p in self._packages(db)
                ]
                return LsResult(entries=entries, error=None)

            # Personal layer: own drafts visible; shared: published only.
            package = (
                self._package_any_status(db, parsed[1])
                if self.layer == "personal"
                else self._package(db, parsed[1])
            )
            if package is None:
                return LsResult(entries=[], error="file_not_found")
            files = self._files(db, package)
            entries = [
                {"path": f"/{package.name}/{f.path}", "is_dir": False, "size": len(f.content)}
                for f in files
            ]
            dirs = {
                f"/{package.name}/{parts[0]}"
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
        base = path or "/"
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
                    full = f"/{package.name}/{record.path}"
                    if fnmatch.fnmatch(full, pattern) or fnmatch.fnmatch(
                        full.removeprefix("/"), pattern.lstrip("/")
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
                    full = f"/{package.name}/{record.path}"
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


class PersonalSkillBackend(DbSkillBackend):
    """One user's personal skill layer: published packages are readable, and
    the agent may create/update files here (ch07: personal space is writable).

    Writes land in the database as draft packages owned by the user; an
    explicit admin/user publish action makes them visible. Writes outside the
    user's own layer are rejected by construction (owner filter).
    """

    def __init__(self, tenant_id: str | None = None, owner_user_id: str | None = None):
        super().__init__(tenant_id, layer="personal", owner_user_id=owner_user_id)

    def _ensure_package(self, db: Session, name: str) -> SkillPackage:
        package = self._package_any_status(db, name)
        if package is None:
            package = SkillPackage(
                tenant_id=self.tenant_id, name=name,
                description=f"Personal skill {name}",
                visibility="personal", owner_user_id=self.owner_user_id,
                status="draft", content_hash=None,
            )
            db.add(package)
            db.commit()
        return package

    def _package_any_status(self, db: Session, name: str) -> SkillPackage | None:
        return db.execute(
            select(SkillPackage).where(
                SkillPackage.tenant_id == self.tenant_id,
                SkillPackage.name == name,
                SkillPackage.owner_user_id == self.owner_user_id,
            )
        ).scalar_one_or_none()

    def write(self, file_path: str, content: str) -> WriteResult:
        parsed = _parse(file_path)
        if not parsed or parsed[0] != "package" or not parsed[2]:
            return WriteResult(path=None, error="invalid_path")
        with SyncSessionFactory() as db:
            package = self._ensure_package(db, parsed[1])
            record = db.execute(
                select(SkillFile).where(
                    SkillFile.package_id == package.id, SkillFile.path == parsed[2]
                )
            ).scalar_one_or_none()
            if record is None:
                record = SkillFile(package_id=package.id, path=parsed[2], content=content)
                db.add(record)
            else:
                record.content = content
            db.commit()
            return WriteResult(path=f"/personal/{package.name}/{parsed[2]}", error=None)

    def edit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        parsed = _parse(file_path)
        if not parsed or parsed[0] != "package" or not parsed[2]:
            return EditResult(path=None, occurrences=0, error="invalid_path")
        with SyncSessionFactory() as db:
            package = self._package_any_status(db, parsed[1])
            if package is None:
                return EditResult(path=None, occurrences=0, error="file_not_found")
            record = db.execute(
                select(SkillFile).where(
                    SkillFile.package_id == package.id, SkillFile.path == parsed[2]
                )
            ).scalar_one_or_none()
            if record is None:
                return EditResult(path=None, occurrences=0, error="file_not_found")
            occurrences = record.content.count(old_string)
            if occurrences == 0:
                return EditResult(path=None, occurrences=0, error="string_not_found")
            if occurrences > 1 and not replace_all:
                return EditResult(path=None, occurrences=occurrences, error="multiple_matches")
            record.content = (
                record.content.replace(old_string, new_string)
                if replace_all
                else record.content.replace(old_string, new_string, 1)
            )
            db.commit()
            return EditResult(
                path=f"/personal/{package.name}/{parsed[2]}",
                occurrences=occurrences if replace_all else 1, error=None,
            )

    def delete(self, path: str) -> DeleteResult:
        parsed = _parse(path)
        if not parsed or parsed[0] != "package":
            return DeleteResult(path=None, error="invalid_path")
        with SyncSessionFactory() as db:
            package = self._package_any_status(db, parsed[1])
            if package is None:
                return DeleteResult(path=None, error="file_not_found")
            if parsed[2]:
                record = db.execute(
                    select(SkillFile).where(
                        SkillFile.package_id == package.id, SkillFile.path == parsed[2]
                    )
                ).scalar_one_or_none()
                if record is None:
                    return DeleteResult(path=None, error="file_not_found")
                db.delete(record)
            else:
                for record in self._files(db, package):
                    db.delete(record)
                db.delete(package)
            db.commit()
            return DeleteResult(path=path, error=None)
