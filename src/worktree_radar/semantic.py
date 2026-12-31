"""Heuristic extraction of definitions, references, migrations, and dependencies."""
from __future__ import annotations

import ast
import difflib
import json
import posixpath
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .config import matches

try:
    import tomllib  # type: ignore
except ImportError:  # Python < 3.11
    tomllib = None  # type: ignore


@dataclass
class Hunk:
    i1: int
    i2: int
    j1: int
    j2: int


def diff_lines(old: str, new: str) -> List[Hunk]:
    a = old.splitlines(keepends=True)
    b = new.splitlines(keepends=True)
    start = 0
    limit = min(len(a), len(b))
    while start < limit and a[start] == b[start]:
        start += 1
    end_a, end_b = len(a), len(b)
    while end_a > start and end_b > start and a[end_a - 1] == b[end_b - 1]:
        end_a -= 1
        end_b -= 1
    if start == end_a and start == end_b:
        return []
    # Bound worst-case runtime for very large rewrites.
    if (end_a - start) + (end_b - start) > 12000:
        return [Hunk(start, end_a, start, end_b)]
    sm = difflib.SequenceMatcher(None, a[start:end_a], b[start:end_b], autojunk=False)
    result = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            result.append(Hunk(start + i1, start + i2, start + j1, start + j2))
    return result


def overlaps(x: Hunk, y: Hunk) -> bool:
    if x.i1 == x.i2 and y.i1 == y.i2:
        return x.i1 == y.i1
    if x.i1 == x.i2:
        return y.i1 <= x.i1 < y.i2
    if y.i1 == y.i2:
        return x.i1 <= y.i1 < x.i2
    return max(x.i1, y.i1) < min(x.i2, y.i2)


def describe_hunk(h: Hunk) -> str:
    if h.i1 == h.i2:
        return f"insertion before line {h.i1 + 1}"
    if h.i2 == h.i1 + 1:
        return f"line {h.i1 + 1}"
    return f"lines {h.i1 + 1}-{h.i2}"


CODE_EXT = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".c", ".h", ".cc", ".cpp",
    ".hpp", ".swift", ".scala", ".sh", ".vue", ".svelte",
}
DATA_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".csv", ".tsv", ".sql", ".xml", ".proto", ".graphql", ".env"}


def ext(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


@dataclass(frozen=True)
class Definition:
    kind: str
    signature: str


PATTERNS = {
    "js": [
        ("function", re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^>\n]*>)?\s*\(([^)\n]*)\)", re.M)),
        ("class", re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)()", re.M)),
        ("function", re.compile(r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(([^)\n]*)\)\s*(?::\s*[^=\n]+)?=>", re.M)),
        ("type", re.compile(r"^[ \t]*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)()", re.M)),
    ],
    "go": [
        ("function", re.compile(r"^func\s+(?:\([^)\n]*\)\s*)?([A-Za-z_]\w*)\s*\(([^)\n]*)\)", re.M)),
        ("type", re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)()", re.M)),
    ],
    "rs": [
        ("function", re.compile(r"^[ \t]*(?:pub(?:\([^)\n]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)\s*(?:<[^>\n]*>)?\s*\(([^)\n]*)\)", re.M)),
        ("type", re.compile(r"^[ \t]*(?:pub(?:\([^)\n]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)()", re.M)),
    ],
    "rb": [
        ("function", re.compile(r"^[ \t]*def\s+(?:self\.)?([A-Za-z_]\w*[!?]?)(?:\(([^)\n]*)\))?", re.M)),
        ("class", re.compile(r"^[ \t]*(?:class|module)\s+([A-Z]\w*)()", re.M)),
    ],
}


def language(path: str) -> str:
    e = ext(path)
    if e in (".py", ".pyi"):
        return "py"
    if e in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"):
        return "js"
    return {".go": "go", ".rs": "rs", ".rb": "rb"}.get(e, "")


def definitions(path: str, text: Optional[str]) -> Optional[Dict[str, Tuple[Definition, ...]]]:
    """Extract named definitions. None means the file is unsupported or unparsable."""
    lang = language(path)
    if text is None or not lang:
        return None
    found: Dict[str, List[Definition]] = {}

    def add(name: str, kind: str, signature: str = "") -> None:
        found.setdefault(name, []).append(Definition(kind, re.sub(r"\s+", " ", signature).strip()))

    if lang == "py":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return None
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Normalize parameter syntax across supported Python versions.
                args = node.args
                positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
                parts = [a.arg for a in positional]
                defaults_start = len(positional) - len(args.defaults)
                for k, default in enumerate(args.defaults):
                    idx = defaults_start + k
                    parts[idx] += "=" + ast.dump(default)
                if args.vararg:
                    parts.append("*" + args.vararg.arg)
                elif args.kwonlyargs:
                    parts.append("*")
                for a, default in zip(args.kwonlyargs, args.kw_defaults):
                    parts.append(a.arg + ("=" + ast.dump(default) if default is not None else ""))
                if args.kwarg:
                    parts.append("**" + args.kwarg.arg)
                add(node.name, "function", ", ".join(parts))
            elif isinstance(node, ast.ClassDef):
                add(node.name, "class")
    else:
        for kind, rx in PATTERNS[lang]:
            for m in rx.finditer(text):
                add(m.group(1), kind, m.group(2) or "")
    return {k: tuple(v) for k, v in found.items()}


def readable_signature(sig: str) -> str:
    # Shorten Python AST dumps of default values for human-readable reports.
    parts = re.split(r", (?=[A-Za-z_*][\w*]*(?:=|,|$))", sig)
    out = []
    for p in parts:
        if "=" in p:
            name, value = p.split("=", 1)
            m = re.fullmatch(r"Constant\(value=(.*?)(?:, kind=None)?\)", value)
            if m:
                value = m.group(1)
            elif re.match(r"[A-Z]\w*\(", value):
                value = "..."
            p = name + "=" + value
        out.append(p)
    return ", ".join(out)


IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def identifiers(lines: List[Tuple[int, str]]) -> Dict[str, Tuple[int, str]]:
    result: Dict[str, Tuple[int, str]] = {}
    for number, line in lines:
        stripped = line.lstrip()
        if stripped.startswith(("#", "//", "/*")) or stripped == "*":
            continue
        for word in IDENT.findall(line):
            if word not in result:
                result[word] = (number, line.strip())
    return result


ECOSYSTEMS = {
    "node": {"package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb"},
    "python": {"pyproject.toml", "requirements.txt", "poetry.lock", "uv.lock", "Pipfile", "Pipfile.lock", "pdm.lock", "setup.py", "setup.cfg"},
    "rust": {"Cargo.toml", "Cargo.lock"},
    "go": {"go.mod", "go.sum"},
    "ruby": {"Gemfile", "Gemfile.lock"},
    "php": {"composer.json", "composer.lock"},
    "nix": {"flake.lock"},
    "dotnet": {"packages.lock.json"},
}
LOCKFILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
    "poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock", "Cargo.lock", "go.sum",
    "Gemfile.lock", "composer.lock", "flake.lock", "packages.lock.json",
}


def dependency_group(path: str) -> Optional[Tuple[str, str]]:
    directory, name = posixpath.split(path)
    if re.fullmatch(r"requirements(?:[-_.][\w.-]+)?\.txt", name):
        return directory, "python"
    for eco, names in ECOSYSTEMS.items():
        if name in names:
            return directory, eco
    return None


REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")


def _requirement(line: str) -> Optional[Tuple[str, str]]:
    line = line.split(" #", 1)[0].strip()
    if not line or line.startswith(("#", "-")) or "://" in line.split(" ")[0]:
        return None
    m = REQ.match(line)
    if not m:
        return None
    spec = m.group(3).strip()
    if spec and not spec.startswith(("<", ">", "=", "!", "~", ";", "@", "(")):
        return None
    name = re.sub(r"[-_.]+", "-", m.group(1)).lower()
    return name, ((m.group(2) or "") + spec).strip()


def _toml(text: str) -> Optional[dict]:
    if tomllib is not None:
        try:
            return tomllib.loads(text)
        except ValueError:
            return None
    return _simple_toml(text)


def _simple_toml(text: str) -> Optional[dict]:
    """Fallback parser for the dependency tables used on Python 3.9 and 3.10."""
    result: dict = {}
    section: dict = result
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = result
            name = line.strip("[]").strip()
            for key in name.split("."):
                key = key.strip().strip('"').strip("'")
                if key not in section or not isinstance(section[key], dict):
                    section[key] = {}
                section = section[key]
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().strip('"').strip("'")
        value = value.strip()
        while value.startswith("[") and value.count("[") > value.count("]") and i < len(lines):
            value += "\n" + lines[i]
            i += 1
        if value.startswith("["):
            section[key] = [m.group(1) if m.group(1) is not None else m.group(2)
                            for m in re.finditer(r'"([^"\\]*)"|\'([^\'\\]*)\'', value)]
        elif value[:1] in ("'", '"'):
            q = value[0]
            end = value.find(q, 1)
            section[key] = value[1:end] if end >= 0 else value[1:]
        else:
            section[key] = value
    return result


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def dependencies(path: str, text: Optional[str]) -> Dict[str, str]:
    if not text:
        return {}
    name = posixpath.basename(path)
    result: Dict[str, str] = {}

    def add_req(scope: str, item) -> None:
        if isinstance(item, str):
            parsed = _requirement(item)
            if parsed:
                result[f"{scope}:{parsed[0]}"] = parsed[1]

    if name == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        for scope in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            for key, value in _dict(_dict(data).get(scope)).items():
                result[f"{scope}:{key}"] = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    elif re.fullmatch(r"requirements(?:[-_.][\w.-]+)?\.txt", name):
        for line in text.splitlines():
            add_req("dependencies", line)
    elif name in ("pyproject.toml", "Cargo.toml"):
        data = _dict(_toml(text))
        if name == "Cargo.toml":
            for scope in ("dependencies", "dev-dependencies", "build-dependencies"):
                for key, value in _dict(data.get(scope)).items():
                    result[f"{scope}:{key}"] = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
        else:
            project = _dict(data.get("project"))
            deps = project.get("dependencies", [])
            if isinstance(deps, list):
                for item in deps:
                    add_req("dependencies", item)
            for scope, items in _dict(project.get("optional-dependencies")).items():
                if isinstance(items, list):
                    for item in items:
                        add_req(f"optional.{scope}", item)
            poetry = _dict(_dict(data.get("tool")).get("poetry"))
            for scope in ("dependencies", "dev-dependencies"):
                for key, value in _dict(poetry.get(scope)).items():
                    result[f"poetry.{scope}:{key}"] = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    elif name == "go.mod":
        in_block = False
        for raw in text.splitlines():
            line = raw.split("//", 1)[0].strip()
            if re.fullmatch(r"require\s*\(", line):
                in_block = True
                continue
            if in_block and line == ")":
                in_block = False
                continue
            if in_block:
                fields = line.split()
            elif line.startswith("require "):
                fields = line.split()[1:]
            else:
                continue
            if len(fields) >= 2:
                result[f"dependencies:{fields[0]}"] = fields[1]
    return result


@dataclass(frozen=True)
class Migration:
    directory: str
    number: str
    unit: str


def migration(path: str, extra_dirs: List[str]) -> Optional[Migration]:
    parts = path.split("/")
    for i in range(len(parts) - 2, -1, -1):
        part = parts[i].lower()
        directory = "/".join(parts[: i + 1])
        known = part in {"migrations", "migration", "migrate", "db_migrations"}
        if part == "versions" and i > 0 and parts[i - 1].lower() in {"alembic", "migrations"}:
            known = True
        if not known and extra_dirs:
            known = matches(directory, extra_dirs)
        if not known:
            continue
        child = parts[i + 1]
        m = re.match(r"^(?:[Vv])?(\d+)(?:[_-].*|\..*|$)", child)
        if not m:
            return None
        # A leading V is the Flyway convention; don't treat other words as versions.
        if child[0] in "Vv" and not re.match(r"^[Vv]\d+__", child):
            return None
        unit = directory + "/" + child
        unit = re.sub(r"\.(up|down)(\.[^.]+)$", r"\2", unit)
        return Migration(directory, str(int(m.group(1))), unit)
    return None


def module_names(path: str) -> List[str]:
    e = ext(path)
    stem = path[: -len(e)] if e else path
    parts = stem.split("/")
    if parts and parts[-1] in ("__init__", "index", "mod"):
        parts = parts[:-1]
    return parts


def file_reference(line: str, path: str, imports: bool = True) -> bool:
    """Whether a line appears to reference a repository file."""
    base = posixpath.basename(path)
    if not base:
        return False
    # Full relative path or distinctive filename.
    for candidate in dict.fromkeys([path, base]):
        if "." not in candidate and candidate != path:
            continue
        rx = r"(?<![\w.-])" + re.escape(candidate) + r"(?![\w-]|\.[\w])"
        if candidate == path and "/" in path:
            if re.search(rx, line):
                return True
        elif candidate == base and re.search(rx, line):
            return True
    if not imports:
        return False
    lang = language(path)
    parts = module_names(path)
    if not parts:
        return False
    name = parts[-1]
    if lang == "py":
        s = line.strip()
        if s.startswith("import "):
            for item in s[len("import "):].split(","):
                mod = item.strip().split()[0] if item.strip() else ""
                mp = mod.split(".")
                if mp and mp[-1] == name and (len(mp) <= len(parts)) and parts[-len(mp):] == mp:
                    return True
        m = re.match(r"from\s+([.\w]+)\s+import\s+(.+)", s)
        if m:
            mod, imported = m.groups()
            mp = [x for x in mod.lstrip(".").split(".") if x]
            if mp and mp[-1] == name and len(mp) <= len(parts) and parts[-len(mp):] == mp:
                return True
            names = [x.strip().split(" as ")[0].strip(" ()") for x in imported.split(",")]
            if name in names and (not mp or (len(parts) >= 2 and mp[-1] == parts[-2])):
                return True
    elif lang == "js":
        for m in re.finditer(r"""(?:from\s*|require\s*\(\s*|import\s*\(\s*|import\s*)['"]([^'"]+)['"]""", line):
            spec = m.group(1)
            spec_parts = module_names(spec) if ext(spec) in CODE_EXT else spec.split("/")
            while spec_parts and spec_parts[-1] in ("index",):
                spec_parts = spec_parts[:-1]
            spec_parts = [p for p in spec_parts if p not in (".", "..", "@", "~", "")]
            if spec_parts and spec_parts[-1] == name:
                n = min(len(spec_parts), len(parts))
                if spec_parts[-n:] == parts[-n:]:
                    return True
                # Aliased imports such as @/components/name are less exact.
                if len(spec_parts) == 1 and spec.startswith(("./", "../")):
                    return True
    return False
