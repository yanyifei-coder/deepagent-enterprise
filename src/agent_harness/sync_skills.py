"""Mirror published skill files into the sandbox before each run.

ch07 guidance: scripts shipped in a skill can only be executed if the files
reach the sandbox. The read path goes through DbSkillBackend (virtual
/skills/tenant/...); this middleware additionally uploads the same files to
/workspace/skills/<name>/... so `execute("python /workspace/skills/x/scripts/run.py")`
works.
"""

import logging

from langchain.agents.middleware.types import AgentMiddleware

from .context import Principal
from .db import SkillFile, SyncSessionFactory
from .skills import published_packages

logger = logging.getLogger(__name__)


class SkillSandboxSync(AgentMiddleware):
    def __init__(self, principal: Principal, *, sandbox_backend=None):
        self._principal = principal
        self._sandbox_backend = sandbox_backend

    def _mirror_files(self) -> list[tuple[str, bytes]]:
        files: list[tuple[str, bytes]] = []
        with SyncSessionFactory() as db:
            for package in published_packages(db, self._principal.tenant_id):
                rows = (
                    db.query(SkillFile)
                    .filter(SkillFile.package_id == package.id)
                    .all()
                )
                for row in rows:
                    files.append((f"skills/shared/{package.name}/{row.path}", row.content.encode()))
            for package in published_packages(db, self._principal.tenant_id, self._principal.user_id):
                rows = (
                    db.query(SkillFile)
                    .filter(SkillFile.package_id == package.id)
                    .all()
                )
                for row in rows:
                    files.append((f"skills/personal/{package.name}/{row.path}", row.content.encode()))
        return files

    def before_agent(self, state, runtime) -> dict | None:
        files = self._mirror_files()
        if not files:
            return None
        backend = self._sandbox_backend
        if backend is None:
            logger.debug("no sandbox backend available; skill sync skipped")
            return None
        try:
            backend.upload_files(files)
        except Exception:
            logger.warning("skill sandbox sync failed", exc_info=True)
        return None
