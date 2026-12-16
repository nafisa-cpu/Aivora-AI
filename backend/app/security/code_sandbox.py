import ast
import subprocess
import sys
import tempfile
from pathlib import Path

BLOCKED_MODULES = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "socket",
        "ctypes",
        "shutil",
        "pathlib",
        "importlib",
        "http",
        "urllib",
        "httpx",
        "requests",
    }
)


def validate_python_snippet(code: str) -> tuple[bool, list[str]]:
    """Static AST check before any isolated execution; never uses eval/exec in main process."""
    issues: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, [f"SyntaxError on line {exc.lineno}: {exc.msg}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in BLOCKED_MODULES:
                    issues.append(f"Module '{root}' is blocked in sandboxed mode.")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in BLOCKED_MODULES:
                issues.append(f"Module '{root}' is blocked in sandboxed mode.")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("eval", "exec", "__import__", "open", "compile"):
                issues.append(f"Builtin '{node.func.id}' is blocked in sandboxed mode.")

    return len(issues) == 0, issues


def run_python_sandboxed(code: str, timeout_seconds: int = 3) -> dict:
    """Execute validated Python code in an isolated, time-bounded subprocess."""
    ok, issues = validate_python_snippet(code)
    if not ok:
        return {"ok": False, "stdout": "", "stderr": "\n".join(issues)}

    with tempfile.TemporaryDirectory() as tmpdir:
        script_path = Path(tmpdir) / "snippet.py"
        script_path.write_text(code, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(script_path)],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                env={},
            )
            return {
                "ok": proc.returncode == 0,
                "stdout": proc.stdout[:4000],
                "stderr": proc.stderr[:2000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "stdout": "", "stderr": "Execution timed out in sandbox."}
