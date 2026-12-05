from __future__ import annotations

import json
import sys
from pathlib import Path

from .repository import WorkflowBlocked


def sandboxed_command(args, workspace, temporary):
    """Build the trusted verifier command; model-authored argv never enters here."""
    sandbox = Path("/usr/bin/sandbox-exec")
    if sys.platform != "darwin" or not sandbox.is_file():
        raise WorkflowBlocked("workflow verification requires the macOS sandbox-exec backend")

    def paths(values):
        return " ".join(f"(subpath {json.dumps(str(value), ensure_ascii=False)})" for value in values)

    python = Path(sys.executable)
    readable = (
        workspace, temporary, Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve(),
        python.parent.resolve(), python.resolve(),
        "/System", "/Library/Apple", "/usr", "/bin", "/dev", "/private/etc",
        "/private/var/db/dyld", "/private/var/db/timezone",
    )
    profile = "\n".join((
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        f"(allow file-write* {paths((temporary,))} (literal \"/dev/null\"))",
        f"(deny file-read-data {paths(('/Users', '/private/var/folders', '/private/tmp', '/Volumes'))})",
        f"(allow file-read-data {paths(readable)})",
        "(deny process-fork)",
        "(deny process-exec)",
        f"(allow process-exec (literal {json.dumps(str(python.resolve()), ensure_ascii=False)}))",
    ))
    return [str(sandbox), "-p", profile, *args]
