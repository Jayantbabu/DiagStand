import ast
import hashlib
import json
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
DEFAULT_OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1")
OPENAI_RESPONSES_URL = os.getenv("OPENAI_RESPONSES_URL", "https://api.openai.com/v1/responses")
MAX_FILE_BYTES = 256_000
MAX_PREVIEW_CHARS = 500
MODEL_PREVIEW_CHARS = 1200
MODEL_FILE_LIMIT = 120
SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".next",
    ".nuxt",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "vendor",
    "tmp",
    "temp",
    ".idea",
    ".vscode",
}
TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".cs",
    ".cpp",
    ".cc",
    ".cxx",
    ".c",
    ".h",
    ".hpp",
    ".swift",
    ".kt",
    ".kts",
    ".scala",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".env",
    ".md",
    ".sql",
    ".sh",
    ".ps1",
    ".html",
    ".css",
    ".scss",
    ".less",
    ".vue",
}
IMPORT_PATTERNS = [
    re.compile(r'^\s*import\s+["\'](?P<target>[^"\']+)["\']', re.MULTILINE),
    re.compile(r'^\s*import\s+.+?\s+from\s+["\'](?P<target>[^"\']+)["\']', re.MULTILINE),
    re.compile(r'^\s*export\s+.+?\s+from\s+["\'](?P<target>[^"\']+)["\']', re.MULTILINE),
    re.compile(r'^\s*const\s+.+?=\s+require\(["\'](?P<target>[^"\']+)["\']\)', re.MULTILINE),
    re.compile(r'^\s*from\s+(?P<target>\.+[a-zA-Z0-9_\.]*)\s+import\s+', re.MULTILINE),
    re.compile(r'^\s*from\s+(?P<target>[a-zA-Z0-9_\.]+)\s+import\s+', re.MULTILINE),
    re.compile(r'^\s*import\s+(?P<target>[a-zA-Z0-9_\.]+)', re.MULTILINE),
]
CLASS_PATTERNS = [
    re.compile(r"^\s*class\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE),
    re.compile(r"^\s*export\s+class\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE),
]
FUNCTION_PATTERNS = [
    re.compile(r"^\s*def\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
    re.compile(r"^\s*async\s+def\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
    re.compile(r"^\s*function\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
    re.compile(r"^\s*export\s+function\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
    re.compile(r"^\s*export\s+async\s+function\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
]
ENTRYPOINT_CANDIDATES = {
    "main.py",
    "app.py",
    "server.py",
    "index.js",
    "index.ts",
    "main.ts",
    "main.js",
    "package.json",
    "pyproject.toml",
    "docker-compose.yml",
    "Dockerfile",
}
REPO_URL_PATTERN = re.compile(r"https?://[^\s\"']+|git@[^\s\"']+")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def openapi_spec() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "DiagStand Analyzer API",
            "version": "0.1.0",
            "description": (
                "Clone a repository, analyze its structure, and use an OpenAI model to emit "
                "diagram-friendly architecture JSON."
            ),
        },
        "servers": [
            {
                "url": "/",
            }
        ],
        "paths": {
            "/health": {
                "get": {
                    "summary": "Health check",
                    "responses": {
                        "200": {
                            "description": "Server status",
                        }
                    },
                }
            },
            "/analyze": {
                "post": {
                    "summary": "Analyze a repository",
                    "description": (
                        "Clones the target repository, extracts structure, then asks an OpenAI "
                        "model to produce architecture JSON."
                    ),
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/AnalyzeRequest"
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "Architecture output",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/AnalyzeResponse"
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/chat": {
                "post": {
                    "summary": "Chat-style analysis endpoint",
                    "description": (
                        "Accepts a natural-language message containing a repository URL or an explicit "
                        "repo_url and returns both a human reply and architecture JSON."
                    ),
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/ChatRequest"
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "Chat response",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/ChatResponse"
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/openapi.json": {
                "get": {
                    "summary": "OpenAPI document",
                    "responses": {
                        "200": {
                            "description": "OpenAPI specification",
                        }
                    },
                }
            },
            "/docs": {
                "get": {
                    "summary": "Swagger UI",
                    "responses": {
                        "200": {
                            "description": "Interactive Swagger UI page",
                            "content": {
                                "text/html": {
                                    "schema": {
                                        "type": "string"
                                    }
                                }
                            },
                        }
                    },
                }
            },
        },
        "components": {
            "schemas": {
                "AnalyzeRequest": {
                    "type": "object",
                    "properties": {
                        "repo_url": {"type": "string", "format": "uri"},
                        "branch": {"type": "string"},
                        "openai_api_key": {"type": "string"},
                        "model": {"type": "string"},
                    },
                    "required": ["repo_url"],
                },
                "ChatRequest": {
                    "type": "object",
                    "properties": {
                        "message": {"type": "string"},
                        "repo_url": {"type": "string", "format": "uri"},
                        "branch": {"type": "string"},
                        "openai_api_key": {"type": "string"},
                        "model": {"type": "string"},
                    },
                },
                "AnalyzeResponse": {
                    "type": "object",
                    "properties": {
                        "architecture": {"type": "object"},
                        "model": {"type": "string"},
                        "source": {"type": "object"},
                        "summary": {"type": "object"},
                        "raw_graph": {"type": "object"},
                    },
                    "required": ["architecture", "model", "source", "summary", "raw_graph"],
                },
                "ChatResponse": {
                    "type": "object",
                    "properties": {
                        "reply": {"type": "string"},
                        "analysis": {"type": "object"},
                        "architecture": {"type": "object"},
                        "model": {"type": "string"},
                    },
                    "required": ["reply", "analysis", "architecture", "model"],
                },
            }
        },
    }


def swagger_ui_html() -> str:
    return """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>DiagStand API Docs</title>
    <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css" />
    <style>
      body { margin: 0; background: #f6f7fb; }
      .topbar { display: none; }
    </style>
  </head>
  <body>
    <div id="swagger-ui"></div>
    <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
    <script>
      window.ui = SwaggerUIBundle({
        url: "/openapi.json",
        dom_id: "#swagger-ui",
        deepLinking: true,
        presets: [SwaggerUIBundle.presets.apis],
      });
    </script>
  </body>
</html>
"""


def stable_id(kind: str, value: str) -> str:
    digest = hashlib.sha1(f"{kind}:{value}".encode("utf-8")).hexdigest()
    return f"{kind}_{digest[:12]}"


def is_probably_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_EXTENSIONS:
        return True
    mime, _ = mimetypes.guess_type(path.name)
    return bool(mime and (mime.startswith("text/") or "json" in mime or "xml" in mime))


def read_text_file(path: Path) -> str | None:
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size > MAX_FILE_BYTES or not is_probably_text(path):
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            return path.read_text(encoding="latin-1")
        except UnicodeDecodeError:
            return None
    except OSError:
        return None


def guess_language(path: Path) -> str:
    suffix = path.suffix.lower()
    return {
        ".py": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".java": "java",
        ".go": "go",
        ".rs": "rust",
        ".rb": "ruby",
        ".php": "php",
        ".cs": "csharp",
        ".cpp": "cpp",
        ".cc": "cpp",
        ".cxx": "cpp",
        ".c": "c",
        ".h": "c-header",
        ".hpp": "cpp-header",
        ".swift": "swift",
        ".kt": "kotlin",
        ".json": "json",
        ".yml": "yaml",
        ".yaml": "yaml",
        ".md": "markdown",
        ".sql": "sql",
        ".sh": "shell",
        ".ps1": "powershell",
        ".html": "html",
        ".css": "css",
        ".scss": "scss",
        ".less": "less",
        ".vue": "vue",
    }.get(suffix, "text")


@dataclass
class SymbolInfo:
    kind: str
    name: str
    line: int | None = None


class RepoAnalyzer:
    def __init__(self, repo_url: str, branch: str | None = None) -> None:
        self.repo_url = repo_url
        self.branch = branch
        self.repo_path: Path | None = None
        self.graph_nodes: list[dict[str, Any]] = []
        self.graph_edges: list[dict[str, Any]] = []
        self.file_index: dict[str, dict[str, Any]] = {}
        self.dir_index: dict[str, str] = {}

    def analyze(self) -> dict[str, Any]:
        start = time.time()
        with tempfile.TemporaryDirectory(prefix="diagstand-") as temp_dir:
            target = Path(temp_dir) / "repo"
            self.clone_repo(target)
            self.repo_path = target
            repo_name = self.extract_repo_name()
            repo_id = stable_id("repo", repo_name)
            self.graph_nodes.append(
                {
                    "id": repo_id,
                    "kind": "repo",
                    "name": repo_name,
                    "path": ".",
                    "metadata": {
                        "url": self.repo_url,
                        "branch": self.current_branch(),
                        "commit": self.current_commit(),
                    },
                }
            )
            self.build_directory_graph(repo_id)
            self.build_file_graph(repo_id)
            self.link_imports()
            duration_ms = int((time.time() - start) * 1000)
            return {
                "schema_version": "1.0",
                "generated_at": now_iso(),
                "source": {
                    "repo_url": self.repo_url,
                    "branch": self.current_branch(),
                    "commit": self.current_commit(),
                },
                "summary": self.build_summary(duration_ms),
                "graph": {
                    "nodes": self.graph_nodes,
                    "edges": self.graph_edges,
                },
                "agent_report": self.build_agent_report(),
                "model_context": self.build_model_context(),
            }

    def clone_repo(self, target: Path) -> None:
        cmd = ["git", "clone", "--depth", "1"]
        if self.branch:
            cmd.extend(["--branch", self.branch])
        cmd.extend([self.repo_url, str(target)])
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or completed.stdout.strip() or "git clone failed")

    def extract_repo_name(self) -> str:
        parsed = urllib.parse.urlparse(self.repo_url)
        name = Path(parsed.path).name or "repo"
        if name.endswith(".git"):
            name = name[:-4]
        return name or "repo"

    def current_commit(self) -> str | None:
        return self.run_git(["rev-parse", "HEAD"])

    def current_branch(self) -> str | None:
        return self.run_git(["rev-parse", "--abbrev-ref", "HEAD"])

    def run_git(self, args: list[str]) -> str | None:
        if not self.repo_path:
            return None
        completed = subprocess.run(
            ["git", *args],
            cwd=self.repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            return None
        return completed.stdout.strip() or None

    def build_directory_graph(self, repo_id: str) -> None:
        assert self.repo_path is not None
        self.dir_index["."] = repo_id
        for root, dirs, files in os.walk(self.repo_path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            rel_root = os.path.relpath(root, self.repo_path)
            rel_root = "." if rel_root == "." else rel_root.replace("\\", "/")
            parent_id = self.dir_index.get(rel_root, repo_id)
            for directory in sorted(dirs):
                rel_path = f"{rel_root}/{directory}" if rel_root != "." else directory
                node_id = stable_id("dir", rel_path)
                self.dir_index[rel_path] = node_id
                self.graph_nodes.append(
                    {
                        "id": node_id,
                        "kind": "directory",
                        "name": directory,
                        "path": rel_path,
                        "metadata": {},
                    }
                )
                self.graph_edges.append(
                    {
                        "source": parent_id,
                        "target": node_id,
                        "kind": "contains",
                    }
                )
            _ = files

    def build_file_graph(self, repo_id: str) -> None:
        assert self.repo_path is not None
        for root, dirs, files in os.walk(self.repo_path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            rel_root = os.path.relpath(root, self.repo_path)
            rel_root = "." if rel_root == "." else rel_root.replace("\\", "/")
            container_id = self.dir_index.get(rel_root, repo_id)
            for filename in sorted(files):
                if filename.startswith("."):
                    continue
                file_path = Path(root) / filename
                rel_path = file_path.relative_to(self.repo_path).as_posix()
                file_id = stable_id("file", rel_path)
                text = read_text_file(file_path)
                symbols = self.extract_symbols(rel_path, text)
                imports = self.extract_imports(text or "")
                language = guess_language(file_path)
                file_info = {
                    "id": file_id,
                    "kind": "file",
                    "name": filename,
                    "path": rel_path,
                    "metadata": {
                        "language": language,
                        "size_bytes": file_path.stat().st_size,
                        "text_extractable": text is not None,
                        "entrypoint_hint": filename in ENTRYPOINT_CANDIDATES,
                        "imports": imports,
                        "symbol_count": len(symbols),
                        "preview": (text[:MAX_PREVIEW_CHARS] if text else None),
                    },
                }
                self.graph_nodes.append(file_info)
                self.file_index[rel_path] = file_info
                self.graph_edges.append(
                    {
                        "source": container_id,
                        "target": file_id,
                        "kind": "contains",
                    }
                )
                for symbol in symbols:
                    symbol_path = f"{rel_path}::{symbol.name}"
                    symbol_id = stable_id("symbol", symbol_path)
                    self.graph_nodes.append(
                        {
                            "id": symbol_id,
                            "kind": symbol.kind,
                            "name": symbol.name,
                            "path": symbol_path,
                            "metadata": {
                                "line": symbol.line,
                                "file_path": rel_path,
                            },
                        }
                    )
                    self.graph_edges.append(
                        {
                            "source": file_id,
                            "target": symbol_id,
                            "kind": "declares",
                        }
                    )

    def extract_symbols(self, rel_path: str, text: str | None) -> list[SymbolInfo]:
        if not text:
            return []
        if rel_path.endswith(".py"):
            try:
                tree = ast.parse(text)
            except SyntaxError:
                return []
            found: list[SymbolInfo] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    found.append(SymbolInfo(kind="class", name=node.name, line=node.lineno))
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found.append(SymbolInfo(kind="function", name=node.name, line=node.lineno))
            return found
        found = []
        for pattern in CLASS_PATTERNS:
            for match in pattern.finditer(text):
                found.append(SymbolInfo(kind="class", name=match.group("name")))
        for pattern in FUNCTION_PATTERNS:
            for match in pattern.finditer(text):
                found.append(SymbolInfo(kind="function", name=match.group("name")))
        deduped: dict[tuple[str, str], SymbolInfo] = {}
        for symbol in found:
            deduped[(symbol.kind, symbol.name)] = symbol
        return list(deduped.values())

    def extract_imports(self, text: str) -> list[str]:
        imports: list[str] = []
        for pattern in IMPORT_PATTERNS:
            for match in pattern.finditer(text):
                target = match.group("target").strip()
                if target and target not in imports:
                    imports.append(target)
        return imports

    def link_imports(self) -> None:
        file_paths = set(self.file_index.keys())
        for rel_path, file_info in self.file_index.items():
            imports = file_info["metadata"]["imports"]
            for target in imports:
                target_path = self.resolve_import(rel_path, target, file_paths)
                if not target_path:
                    continue
                target_info = self.file_index.get(target_path)
                if not target_info:
                    continue
                self.graph_edges.append(
                    {
                        "source": file_info["id"],
                        "target": target_info["id"],
                        "kind": "imports",
                        "metadata": {
                            "import": target,
                        },
                    }
                )

    def resolve_import(self, from_path: str, target: str, file_paths: set[str]) -> str | None:
        if target.startswith("."):
            return self.resolve_relative_import(from_path, target, file_paths)
        normalized = target.replace(".", "/")
        candidates = [
            f"{normalized}.py",
            f"{normalized}.ts",
            f"{normalized}.tsx",
            f"{normalized}.js",
            f"{normalized}.jsx",
            f"{normalized}/__init__.py",
            f"{normalized}/index.ts",
            f"{normalized}/index.tsx",
            f"{normalized}/index.js",
            f"{normalized}/index.jsx",
        ]
        for candidate in candidates:
            if candidate in file_paths:
                return candidate
        return None

    def resolve_relative_import(self, from_path: str, target: str, file_paths: set[str]) -> str | None:
        base = Path(from_path).parent.as_posix()
        joined = posixpath.normpath(posixpath.join(base, target))
        candidates = [
            joined,
            f"{joined}.py",
            f"{joined}.ts",
            f"{joined}.tsx",
            f"{joined}.js",
            f"{joined}.jsx",
            f"{joined}/__init__.py",
            f"{joined}/index.ts",
            f"{joined}/index.tsx",
            f"{joined}/index.js",
            f"{joined}/index.jsx",
        ]
        for candidate in candidates:
            cleaned = posixpath.normpath(candidate)
            if cleaned in file_paths:
                return cleaned
        return None

    def build_summary(self, duration_ms: int) -> dict[str, Any]:
        file_nodes = [node for node in self.graph_nodes if node["kind"] == "file"]
        dir_nodes = [node for node in self.graph_nodes if node["kind"] == "directory"]
        symbol_nodes = [
            node for node in self.graph_nodes if node["kind"] in {"class", "function"}
        ]
        language_counts: dict[str, int] = {}
        for node in file_nodes:
            language = node["metadata"]["language"]
            language_counts[language] = language_counts.get(language, 0) + 1
        return {
            "duration_ms": duration_ms,
            "directory_count": len(dir_nodes),
            "file_count": len(file_nodes),
            "symbol_count": len(symbol_nodes),
            "edge_count": len(self.graph_edges),
            "languages": language_counts,
        }

    def build_agent_report(self) -> dict[str, Any]:
        file_nodes = [node for node in self.graph_nodes if node["kind"] == "file"]
        import_edges = [edge for edge in self.graph_edges if edge["kind"] == "imports"]
        entrypoints = [
            node["path"]
            for node in file_nodes
            if node["metadata"].get("entrypoint_hint")
        ]
        heaviest = sorted(
            file_nodes,
            key=lambda item: (
                len(item["metadata"].get("imports", [])),
                item["metadata"].get("size_bytes", 0),
            ),
            reverse=True,
        )[:10]
        return {
            "pipeline": [
                "clone_repository",
                "walk_directory_tree",
                "extract_text_and_symbols",
                "resolve_import_links",
                "emit_graph_json",
            ],
            "entrypoints": entrypoints[:10],
            "most_connected_files": [
                {
                    "path": node["path"],
                    "imports": len(node["metadata"].get("imports", [])),
                    "size_bytes": node["metadata"].get("size_bytes", 0),
                }
                for node in heaviest
            ],
            "graph_observations": [
                f"Detected {len(file_nodes)} files and {len(import_edges)} internal import edges.",
                f"Likely entrypoints include: {', '.join(entrypoints[:5]) or 'none detected'}.",
                "Relationship extraction is heuristic for non-Python languages and can be extended with language-specific parsers.",
            ],
        }

    def build_model_context(self) -> dict[str, Any]:
        file_nodes = [node for node in self.graph_nodes if node["kind"] == "file"]
        ranked_files = sorted(
            file_nodes,
            key=lambda item: (
                item["metadata"].get("entrypoint_hint", False),
                len(item["metadata"].get("imports", [])),
                item["metadata"].get("symbol_count", 0),
                item["metadata"].get("size_bytes", 0),
            ),
            reverse=True,
        )[:MODEL_FILE_LIMIT]
        return {
            "repo_url": self.repo_url,
            "branch": self.current_branch(),
            "commit": self.current_commit(),
            "summary": self.build_summary(duration_ms=0),
            "entrypoints": self.build_agent_report()["entrypoints"],
            "tree": self.build_tree_lines(),
            "files": [
                {
                    "path": node["path"],
                    "language": node["metadata"].get("language"),
                    "entrypoint_hint": node["metadata"].get("entrypoint_hint"),
                    "imports": node["metadata"].get("imports", []),
                    "symbol_count": node["metadata"].get("symbol_count", 0),
                    "preview": (node["metadata"].get("preview") or "")[:MODEL_PREVIEW_CHARS],
                }
                for node in ranked_files
            ],
            "import_edges": [
                edge for edge in self.graph_edges if edge["kind"] == "imports"
            ][:500],
        }

    def build_tree_lines(self) -> list[str]:
        assert self.repo_path is not None
        lines: list[str] = []
        for root, dirs, files in os.walk(self.repo_path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            rel_root = os.path.relpath(root, self.repo_path)
            depth = 0 if rel_root == "." else rel_root.count(os.sep) + 1
            label = "." if rel_root == "." else Path(rel_root).name
            lines.append(f"{'  ' * depth}{label}/")
            for filename in sorted(files):
                if filename.startswith("."):
                    continue
                lines.append(f"{'  ' * (depth + 1)}{filename}")
        return lines[:1500]


class OpenAIArchitectureSynthesizer:
    def __init__(self, api_key: str, model: str | None = None) -> None:
        self.api_key = api_key
        self.model = model or DEFAULT_OPENAI_MODEL

    def synthesize(self, analysis: dict[str, Any], user_goal: str = "") -> dict[str, Any]:
        context = analysis["model_context"]
        prompt = {
            "user_goal": user_goal or "Generate a clean architecture JSON for a project diagram.",
            "repo": {
                "url": context["repo_url"],
                "branch": context["branch"],
                "commit": context["commit"],
            },
            "summary": context["summary"],
            "entrypoints": context["entrypoints"],
            "tree": context["tree"],
            "files": context["files"],
            "import_edges": context["import_edges"],
        }
        schema = self.response_schema()
        payload = {
            "model": self.model,
            "input": [
                {
                    "role": "system",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "You are a software architecture analyst. Infer the structure of the repository, "
                                "identify the major components, and return JSON that can drive a production-scale "
                                "3D dependency diagram. Be concrete, avoid placeholders, and only describe "
                                "relationships supported by the provided repository evidence."
                            ),
                        }
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": json.dumps(prompt),
                        }
                    ],
                },
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "repo_architecture",
                    "schema": schema,
                    "strict": True,
                }
            },
        }
        request = urllib.request.Request(
            OPENAI_RESPONSES_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = response.read().decode("utf-8")
        except Exception as exc:
            raise RuntimeError(f"OpenAI API request failed: {exc}") from exc
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise RuntimeError("OpenAI API returned invalid JSON") from exc
        text = self.extract_text(parsed)
        if not text:
            raise RuntimeError("OpenAI API returned no structured output")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Model output was not valid JSON") from exc

    def extract_text(self, payload: dict[str, Any]) -> str:
        output = payload.get("output", [])
        for item in output:
            for content in item.get("content", []):
                if content.get("type") == "output_text" and content.get("text"):
                    return str(content["text"])
        return ""

    def response_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string"},
                        "summary": {"type": "string"},
                        "architecture_style": {"type": "string"},
                        "primary_languages": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "entrypoints": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "name",
                        "summary",
                        "architecture_style",
                        "primary_languages",
                        "entrypoints",
                    ],
                },
                "components": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string"},
                            "name": {"type": "string"},
                            "kind": {"type": "string"},
                            "path": {"type": "string"},
                            "summary": {"type": "string"},
                            "responsibilities": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "technologies": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "children": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                        "required": [
                            "id",
                            "name",
                            "kind",
                            "path",
                            "summary",
                            "responsibilities",
                            "technologies",
                            "children",
                        ],
                    },
                },
                "relationships": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "source": {"type": "string"},
                            "target": {"type": "string"},
                            "type": {"type": "string"},
                            "reason": {"type": "string"},
                            "strength": {"type": "string"},
                        },
                        "required": ["source", "target", "type", "reason", "strength"],
                    },
                },
                "diagram_hints": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "clusters": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "id": {"type": "string"},
                                    "label": {"type": "string"},
                                    "members": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                    },
                                },
                                "required": ["id", "label", "members"],
                            },
                        },
                        "recommended_focus_order": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["clusters", "recommended_focus_order"],
                },
            },
            "required": ["project", "components", "relationships", "diagram_hints"],
        }


class AgentOrchestrator:
    def respond(self, payload: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        repo_url = str(payload.get("repo_url", "")).strip()
        message = str(payload.get("message", "")).strip()
        api_key = str(payload.get("openai_api_key") or os.getenv("OPENAI_API_KEY") or "").strip()
        model = str(payload.get("model") or os.getenv("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL).strip()
        if not repo_url:
            repo_url = self.extract_repo_url(message)
        if not repo_url:
            return (
                HTTPStatus.BAD_REQUEST,
                {
                    "error": "repo_url is required",
                    "details": "Provide repo_url directly or include a repository URL in the message.",
                },
            )
        if not shutil.which("git"):
            return (HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "git is not installed"})
        if not api_key:
            return (
                HTTPStatus.BAD_REQUEST,
                {
                    "error": "OpenAI API key is required",
                    "details": "Set OPENAI_API_KEY or pass openai_api_key in the request body.",
                },
            )
        try:
            analyzer = RepoAnalyzer(repo_url=repo_url, branch=payload.get("branch"))
            analysis = analyzer.analyze()
            synthesizer = OpenAIArchitectureSynthesizer(api_key=api_key, model=model)
            architecture = synthesizer.synthesize(analysis, user_goal=message)
        except RuntimeError as exc:
            return (
                HTTPStatus.BAD_GATEWAY,
                {"error": "repository analysis failed", "details": str(exc)},
            )
        except Exception as exc:
            return (
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "unexpected server error", "details": str(exc)},
            )
        return (
            HTTPStatus.OK,
            {
                "reply": self.build_reply(analysis, architecture, model),
                "analysis": analysis,
                "architecture": architecture,
                "model": model,
            },
        )

    def extract_repo_url(self, text: str) -> str:
        match = REPO_URL_PATTERN.search(text)
        return match.group(0) if match else ""

    def build_reply(self, analysis: dict[str, Any], architecture: dict[str, Any], model: str) -> str:
        summary = analysis["summary"]
        source = analysis["source"]
        entrypoints = architecture["project"]["entrypoints"]
        entrypoint_text = ", ".join(entrypoints[:3]) if entrypoints else "none detected"
        return (
            f"Analyzed {source['repo_url']} with {model} at commit {source.get('commit') or 'unknown'}. "
            f"Detected {summary['file_count']} files, {summary['directory_count']} directories, "
            f"and {summary['symbol_count']} symbols. Likely entrypoints: {entrypoint_text}."
        )


class ChatServerHandler(BaseHTTPRequestHandler):
    server_version = "DiagStand/0.1"
    orchestrator = AgentOrchestrator()

    def do_GET(self) -> None:
        if self.path == "/openapi.json":
            self.respond_json(HTTPStatus.OK, openapi_spec())
            return
        if self.path == "/docs":
            self.respond_html(HTTPStatus.OK, swagger_ui_html())
            return
        if self.path in {"/", "/health"}:
            self.respond_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "diagstand-analyzer",
                    "timestamp": now_iso(),
                    "docs_url": "/docs",
                    "openapi_url": "/openapi.json",
                    "routes": {
                        "POST /analyze": {
                            "body": {
                                "repo_url": "https://github.com/org/repo.git",
                                "branch": "optional",
                                "openai_api_key": "optional if OPENAI_API_KEY is set",
                                "model": "optional, defaults to gpt-4.1",
                            }
                        },
                        "POST /chat": {
                            "body": {
                                "message": "Analyze https://github.com/org/repo.git",
                                "repo_url": "optional explicit override",
                                "branch": "optional",
                                "openai_api_key": "optional if OPENAI_API_KEY is set",
                                "model": "optional, defaults to gpt-4.1",
                            }
                        }
                    },
                },
            )
            return
        self.respond_json(HTTPStatus.NOT_FOUND, {"error": "route not found"})

    def do_POST(self) -> None:
        if self.path not in {"/analyze", "/chat"}:
            self.respond_json(HTTPStatus.NOT_FOUND, {"error": "route not found"})
            return
        try:
            payload = self.read_json_body()
        except ValueError as exc:
            self.respond_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        status, response = self.orchestrator.respond(payload)
        if self.path == "/analyze" and status == HTTPStatus.OK:
            self.respond_json(
                status,
                {
                    "architecture": response["architecture"],
                    "model": response["model"],
                    "source": response["analysis"]["source"],
                    "summary": response["analysis"]["summary"],
                    "raw_graph": response["analysis"]["graph"],
                },
            )
            return
        self.respond_json(status, response)

    def read_json_body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            raise ValueError("request body is required")
        try:
            content_length = int(raw_length)
        except ValueError as exc:
            raise ValueError("invalid Content-Length header") from exc
        body = self.rfile.read(content_length)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("request body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        return payload

    def respond_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def respond_html(self, status: HTTPStatus, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT.value)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


def serve() -> None:
    host = os.getenv("HOST", DEFAULT_HOST)
    port = int(os.getenv("PORT", str(DEFAULT_PORT)))
    server = ThreadingHTTPServer((host, port), ChatServerHandler)
    print(f"DiagStand server listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
