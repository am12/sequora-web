"""Which tool calls a public demo run may make.

Visitors control the prompt, so the agent's tool surface is treated as
untrusted input. The run gets Sequora's MCP tools plus ``Read`` and
``ToolSearch`` from Claude Code; every other built-in is withheld at launch.
This check runs before each call as a PreToolUse hook and blocks:

* MCP tools listed in ``blocked_tools`` (file manipulation, plotting to disk,
  cluster-scale compute);
* ``Read`` outside the run's own folder (which holds only the visitor's
  sequence when it is too long to inline) and the host's agent policy;
* any MCP argument that names a file or directory outside that folder, and
  database or genome names containing a path separator.
"""

from __future__ import annotations

import os

BUILTINS = ("Read", "ToolSearch")
WITHHELD_BUILTINS = (
    "Bash", "BashOutput", "KillShell", "Write", "Edit", "MultiEdit", "NotebookEdit",
    "Glob", "Grep", "WebFetch", "WebSearch", "Task", "Agent", "TodoWrite",
    "Skill", "SlashCommand", "ExitPlanMode", "ListMcpResourcesTool", "ReadMcpResourceTool",
)
PATH_KEYS = {
    "input_file", "fasta_file", "output_file", "source_gff", "target_genome", "source_genome",
    "sequence_file", "gff_path", "genome_path", "pdb_file", "annotation_gff", "file_path", "path",
}
NAME_KEYS = {"database", "genome", "genome_build", "msigdb_version"}
# Host policy the agent may be told to read by managed Claude Code settings
# (Stanford's Sherlock directs every session to /etc/agents/AGENTS.md).
POLICY_DIRS = ("/etc/agents",)


class ToolPolicy:
    def __init__(self, blocked_tools: tuple[str, ...]):
        self.blocked = set(blocked_tools)

    def allows(self, tool: str) -> bool:
        return self.check(tool, {}, run_dir=None) is None

    def check(self, tool: str, args: dict, run_dir: str | None) -> str | None:
        """None if the call may proceed, else the reason it may not."""
        if tool.startswith("mcp__"):
            parts = tool.split("__", 2)
            if len(parts) != 3 or parts[1] == "paperclip":
                return "This tool is not available in the web demo."
            if parts[2] in self.blocked or tool in self.blocked:
                return "This tool is not available in the web demo."
            return _check_args(args, run_dir)
        if tool == "ToolSearch":
            return None
        if tool == "Read":
            target = args.get("file_path") or args.get("path") or ""
            if run_dir is None or _inside(target, run_dir) or any(_inside(target, d) for d in POLICY_DIRS):
                return None
            return "Read is limited to this analysis's own files."
        return "This tool is not available in the web demo."


def _check_args(args: dict, run_dir: str | None, depth: int = 0) -> str | None:
    if depth > 4 or not isinstance(args, dict):
        return None
    for key, value in args.items():
        if isinstance(value, dict):
            reason = _check_args(value, run_dir, depth + 1)
            if reason:
                return reason
            continue
        values = value if isinstance(value, list) else [value]
        for v in values:
            if not isinstance(v, str) or not v:
                continue
            k = key.lower()
            looks_like_path = v.startswith(("/", "~")) or "../" in v or "/.." in v
            if k in PATH_KEYS or looks_like_path:
                if run_dir is None or not _inside(v, run_dir):
                    return f"'{key}' may only refer to files created for this analysis."
            elif k in NAME_KEYS and ("/" in v or "\\" in v):
                return f"'{key}' must be a database name, not a path."
    return None


def _inside(target: str, run_dir: str) -> bool:
    if not target:
        return False
    base = os.path.realpath(run_dir)
    # Expand "~" before deciding whether the path is relative: "~/x" names the
    # home directory, not a "~" folder inside the run.
    target = os.path.expanduser(target)
    path = target if os.path.isabs(target) else os.path.join(base, target)
    real = os.path.realpath(path)
    return real == base or real.startswith(base + os.sep)
