"""The docs describe the software in this repository, and nothing else.

Every link, endpoint, request body, MCP argument, setting, chart value, moon
task and repository path that a page shows is looked up in the code that
defines it. Renaming one of them fails here until the page follows. The CLI
suite does the same for `sibyl` commands.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import shlex
import tomllib
import unicodedata
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import patch
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest
import yaml
from fastapi.routing import iter_route_contexts
from jsonschema import Draft202012Validator
from pydantic import BaseModel
from pydantic_core import PydanticUndefined

from sibyl.api.app import create_api_app
from sibyl.config import Settings, settings
from sibyl.main import create_combined_app
from sibyl.server import create_mcp_server
from sibyl_core.config import CoreConfig

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
METHODS = "GET|POST|PUT|PATCH|DELETE"


class Fence(NamedTuple):
    language: str
    text: str
    line: int


def _published(path: Path) -> bool:
    parts = path.relative_to(DOCS).parts
    internal = path.stem.isupper() or (parts[0] == "architecture" and parts[1][0].isupper())
    return not internal and not {"node_modules", ".vitepress"} & set(parts)


SITE_PAGES = sorted(path for path in DOCS.rglob("*.md") if _published(path))
REPO_PAGES = sorted(
    path
    for pattern in ("*.md", "apps/*/*.md", "packages/python/*/*.md", "skills/**/*.md")
    for path in (
        *ROOT.glob(pattern),
        *ROOT.glob(f"hooks/{pattern}"),
        *ROOT.glob(f"infra/*/{pattern}"),
    )
    if not path.is_symlink() and "node_modules" not in path.parts
)
PAGES = [*SITE_PAGES, *dict.fromkeys(REPO_PAGES)]


def _name(page: Path) -> str:
    return str(page.relative_to(ROOT))


@cache
def _fences(page: Path) -> list[Fence]:
    found: list[Fence] = []
    opened: tuple[str, str, int] | None = None
    body: list[str] = []
    for number, line in enumerate(page.read_text().splitlines(), 1):
        mark = re.match(r"\s*(`{3,}|~{3,})\s*([\w-]*)", line)
        if opened is None and mark:
            opened, body = (mark[1], mark[2], number), []
        elif opened and mark and mark[1].startswith(opened[0]) and not mark[2]:
            found.append(Fence(opened[1], "\n".join(body), opened[2]))
            opened = None
        elif opened:
            body.append(line)
    return found


@cache
def _prose(page: Path) -> str:
    """The page with its code blocks blanked out, so line numbers still fit."""
    lines = page.read_text().splitlines()
    for fence in _fences(page):
        for number in range(fence.line - 1, fence.line + fence.text.count("\n") + 2):
            if number < len(lines):
                lines[number] = ""
    return "\n".join(lines)


def _report(problems: list[str]) -> None:
    assert not problems, "\n" + "\n".join(dict.fromkeys(problems))


# Links


def _site_slug(heading: str) -> str:
    """The anchor VitePress gives a heading."""
    text = unicodedata.normalize("NFKD", heading)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(
        r"[\s~`!@#$%^&*()\-_+=\[\]{}|\\;:\"'\u201c\u201d\u2018\u2019<>,.?/]+", "-", text
    ).strip("-")
    return re.sub(r"^(\d)", r"_\1", text).lower()


def _github_slug(heading: str) -> str:
    kept = (char for char in heading.strip().lower() if char.isalnum() or char in " -_")
    return "".join(kept).replace(" ", "-")


@cache
def _anchors(page: Path) -> set[str]:
    slug = _site_slug if DOCS in page.parents else _github_slug
    seen: Counter[str] = Counter()
    anchors = set(re.findall(r"(?:id|name)=\"([^\"]+)\"", _prose(page)))
    for heading in re.findall(r"^#{1,6}\s+(.+?)\s*$", _prose(page), re.MULTILINE):
        if own := re.search(r"\{#([\w-]+)\}$", heading):
            anchors.add(own[1])
            continue
        text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "")
        base = slug(re.sub(r"\*\*?|(?<!\w)_|_(?!\w)", "", text))
        anchors.add(f"{base}-{seen[base]}" if seen[base] else base)
        seen[base] += 1
    return anchors


def _links(page: Path) -> list[str]:
    text = re.sub(r"`[^`\n]*`", "", _prose(page))
    return [
        *re.findall(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)", text),
        *re.findall(r"(?:href|src)=\"([^\"]+)\"", text),
        *re.findall(r"^\s*link:\s*(\S+)", text, re.MULTILINE),
        *re.findall(r"^\[[^\]]+\]:\s*(\S+)", text, re.MULTILINE),
    ]


def _target(page: Path, link: str) -> Path | None:
    """The file a relative link opens, or None when there is none."""
    path = unquote(link.split("#", maxsplit=1)[0].split("?", maxsplit=1)[0])
    if not path:
        return page
    on_site = page in SITE_PAGES
    base = DOCS / path.lstrip("/") if on_site and path.startswith("/") else page.parent / path
    base = base.resolve()
    options = [base, base.with_name(f"{base.name}.md"), base / "index.md"]
    options += [base.with_suffix(".md"), DOCS / "public" / path.lstrip("/")] if on_site else []
    return next((option for option in options if option.is_file()), base if base.is_dir() else None)


def test_every_link_opens_a_page_and_a_heading_that_exist() -> None:
    problems = []
    for page in PAGES:
        for link in _links(page):
            if urlsplit(link).scheme or link.startswith("//"):
                continue
            target = _target(page, link)
            if target is None:
                problems.append(f"{_name(page)}: {link} opens nothing")
            elif "#" in link and target.suffix == ".md":
                anchor = unquote(link.split("#", 1)[1])
                if anchor not in _anchors(target):
                    problems.append(f"{_name(page)}: {link} has no such heading")
            if page in SITE_PAGES and target in REPO_PAGES:
                problems.append(f"{_name(page)}: {link} leaves the site, so it needs a full URL")
    _report(problems)


def test_every_callout_closes() -> None:
    """A `:::` marker works only on a line of its own.

    The formatter joins a marker to the text beside it unless a blank line
    keeps them apart, and the callout then swallows the rest of the page.
    """
    problems = []
    for page in SITE_PAGES:
        opened: list[int] = []
        fenced = False
        for number, line in enumerate(page.read_text().splitlines(), 1):
            text = line.strip()
            if text.startswith(("```", "~~~")):
                fenced = not fenced
            elif fenced or ":::" not in text:
                continue
            elif text == ":::":
                if opened:
                    opened.pop()
                else:
                    problems.append(f"{_name(page)}:{number} closes nothing")
            elif text.startswith(":::") and ":::" not in text[3:]:
                opened.append(number)
            else:
                problems.append(f"{_name(page)}:{number} has ::: inside a line")
        problems += [f"{_name(page)}:{number} never closes" for number in opened]
    _report(problems)


def test_links_to_this_repository_and_its_site_point_at_files_that_exist() -> None:
    problems = []
    for page in PAGES:
        text = page.read_text()
        for path in re.findall(
            r"github\.com/hyperb1iss/sibyl/(?:blob|tree)/main/([^\s)#\"`>]+)", text
        ):
            if not (ROOT / path).exists():
                problems.append(f"{_name(page)}: there is no {path} on main")
        for path in re.findall(r"hyperb1iss\.github\.io/sibyl/([^\s)#\"`>]*)", text):
            stem = path.removesuffix(".html")
            if path and not any(
                (DOCS / option).is_file()
                for option in (f"{stem}.md", f"{stem}/index.md", f"public/{path}")
            ):
                problems.append(f"{_name(page)}: the site has no {path}")
    _report(problems)


def test_every_page_is_in_a_sidebar_and_every_sidebar_entry_is_a_page() -> None:
    config = (DOCS / ".vitepress/config.mts").read_text()
    linked = set(re.findall(r"link:\s*\"(/[^\"]*)\"", config))
    wrong = [link for link in linked if _target(SITE_PAGES[0], link) is None]
    listed = {_target(SITE_PAGES[0], link) for link in linked}
    lost = [_name(page) for page in SITE_PAGES if page not in listed and page != DOCS / "index.md"]
    assert (wrong, lost) == ([], [])


# REST


@cache
def _openapi() -> dict[str, Any]:
    return create_api_app().openapi()


@cache
def _operations() -> list[tuple[re.Pattern[str], str, dict[str, Any]]]:
    found = []
    for path, methods in _openapi()["paths"].items():
        pattern = re.sub(r"\\\{[^}]*\\\}", "[^/]+", re.escape(f"/api{path}"))
        if "file_path" in path or ":path" in path:
            pattern = pattern.replace("[^/]+", ".+")
        found += [(re.compile(f"{pattern}$"), method.upper(), op) for method, op in methods.items()]
    # A literal path wins over a parameter, as it does in the server.
    return sorted(found, key=lambda item: item[0].pattern.count("[^/]+"))


def _operation(method: str, path: str) -> dict[str, Any] | None:
    return next((op for p, verb, op in _operations() if verb == method and p.match(path)), None)


@cache
def _unlisted_paths() -> set[str]:
    """Paths the server answers but keeps out of its OpenAPI schema, /mcp among them."""
    with patch.object(settings, "mcp_auth_mode", "on"):
        mcp = create_mcp_server().streamable_http_app()
    paths = [f"/api{context.path}" for context in iter_route_contexts(create_api_app().routes)]
    paths += [getattr(route, "path", "") for route in (*create_combined_app().routes, *mcp.routes)]
    return {path.rstrip("/") for path in paths if path}


class Call(NamedTuple):
    method: str
    path: str
    query: list[str]
    body: Any
    where: str


def _json(text: str) -> Any:
    """A JSON example. Comments and an elided rest are allowed in it."""
    text = re.sub(r"(?m)(^|\s)//.*$", "", text)
    text = re.sub(r",?\s*\.\.\.\s*(?=[\]}])", "", text)
    return json.loads(text)


def _curl(command: str, where: str) -> Call | None:
    try:
        words = shlex.split(command.replace("\\\n", " "), comments=True)
    except ValueError:
        return None
    url = next((word for word in words if re.match(r"(https?://|\$\w+/|\$\{\w+\}/)", word)), "")
    parts = urlsplit(re.sub(r"^\$\{?\w+\}?", "http://server", url))
    if not parts.path.startswith("/api/"):
        return None

    def values(*flags: str) -> list[str]:
        return [words[i + 1] for i, word in enumerate(words[:-1]) if word in flags]

    data = values("-d", "--data", "--json", "--data-raw")
    method = (values("-X", "--request") or ["POST" if data else "GET"])[0]
    body = None
    if data and data[0].lstrip().startswith(("{", "[")):
        body = _json(re.sub(r"\$\{?\w+\}?", "x", data[0]))
    return Call(method, parts.path, [key for key, _ in parse_qsl(parts.query)], body, where)


def _calls(page: Path) -> list[Call]:
    calls = []
    fences = _fences(page)
    lines = page.read_text().splitlines()
    for index, fence in enumerate(fences):
        where = f"{_name(page)}:{fence.line}"
        if fence.language in {"bash", "sh", "console"}:
            for command in re.split(r"(?m)^(?=.*\bcurl\b)", fence.text):
                if (start := command.find("curl ")) >= 0:
                    call = _curl(command[start:], where)
                    calls += [call] if call else []
        if fence.language != "http":
            continue
        for method, target in re.findall(rf"^({METHODS}) (\S+)", fence.text, re.MULTILINE):
            parts = urlsplit(target)
            body = None
            following = fences[index + 1] if index + 1 < len(fences) else None
            if following and following.language == "json" and method in {"POST", "PUT", "PATCH"}:
                between = lines[fence.line + fence.text.count("\n") + 2 : following.line - 1]
                if not re.search(r"(?im)^#|respon|return|answer", "\n".join(between)):
                    body = _json(following.text)
            query = [key for key, _ in parse_qsl(parts.query, True)]
            calls.append(Call(method, parts.path, query, body, where))
    for method, target in re.findall(rf"`({METHODS}) (/[^\s`]*)`", _prose(page)):
        parts = urlsplit(target)
        query = [key for key, _ in parse_qsl(parts.query, True)]
        calls.append(Call(method, parts.path, query, None, _name(page)))
    return calls


def _choices(node: dict[str, Any]) -> list[dict[str, Any]]:
    """The plain schemas a schema stands for, with references followed."""
    if "$ref" in node:
        return _choices(_openapi()["components"]["schemas"][node["$ref"].rsplit("/", 1)[1]])
    nested = [*node.get("anyOf", []), *node.get("oneOf", []), *node.get("allOf", [])]
    return [choice for item in nested for choice in _choices(item)] or [node]


JSON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def _mismatches(value: Any, node: dict[str, Any], at: str = "") -> list[str]:
    """Where an example differs from its schema: unknown or missing keys, types, values."""
    fitting = [
        choice
        for choice in _choices(node)
        if "type" not in choice or isinstance(value, JSON_TYPES.get(choice["type"], object))
    ]
    if not fitting:
        return [f"{at or 'body'} has the wrong type"]
    allowed = [option for choice in fitting for option in choice.get("enum", [])]
    if allowed and all("enum" in choice for choice in fitting) and value not in allowed:
        return [f"{at} cannot be {value!r}"]
    if isinstance(value, list):
        items = next((c["items"] for c in fitting if isinstance(c.get("items"), dict)), None)
        return [p for item in value if items for p in _mismatches(item, items, f"{at}[]")]
    if not isinstance(value, dict):
        return []
    results = []
    for choice in fitting:
        properties = choice.get("properties")
        if not properties:
            return []
        problems = [f"{at} needs {key}" for key in choice.get("required", []) if key not in value]
        for key, item in value.items():
            if key in properties:
                problems += _mismatches(item, properties[key], f"{at}.{key}".lstrip("."))
            elif not choice.get("additionalProperties"):
                problems.append(f"{at}.{key}".lstrip(".") + " is not a field")
        results.append(problems)
    return min(results, key=len)


def test_every_documented_request_is_one_the_server_accepts() -> None:
    problems = []
    for page in PAGES:
        for call in _calls(page):
            path = re.sub(r"\$\{?\w+\}?|<[^>]+>", "x", call.path).rstrip("/")
            operation = _operation(call.method, path)
            shown = f"{call.where}: {call.method} {call.path}"
            if operation is None:
                if path and not path.endswith("*") and path not in _unlisted_paths():
                    problems.append(f"{shown} is not served")
                continue
            known = {parameter["name"] for parameter in operation.get("parameters", [])}
            problems += [f"{shown} has no ?{key}=" for key in call.query if key not in known]
            # Sign-in routes read their body by hand, so the schema has none to compare with.
            if call.body is not None and ("requestBody" in operation or "/auth/" not in path):
                content = operation.get("requestBody", {}).get("content", {})
                schema = content.get("application/json", {}).get("schema")
                found = _mismatches(call.body, schema) if schema else ["takes no body"]
                problems += [f"{shown}: {problem}" for problem in found]
    _report(problems)


def _responses(page: Path) -> list[tuple[str, str, Any, str]]:
    """JSON under an endpoint's heading that is introduced as what the server answers."""
    lines = page.read_text().splitlines()
    endpoint: tuple[str, str] | None = None
    previous_end = 0
    found = []
    for fence in _fences(page):
        between = "\n".join(lines[previous_end : fence.line - 1])
        if re.search(r"^#{2,3} ", between, re.MULTILINE):
            endpoint = None
        previous_end = fence.line + fence.text.count("\n") + 2
        if fence.language == "http" and (match := re.match(rf"({METHODS}) (\S+)", fence.text)):
            endpoint = (match[1], urlsplit(match[2]).path)
        last = next((line for line in reversed(between.splitlines()) if line.strip()), "")
        if endpoint and fence.language == "json" and re.search(r"(?i)respon|return|answer", last):
            found.append((*endpoint, _json(fence.text), f"{_name(page)}:{fence.line}"))
    return found


def test_every_documented_response_has_only_fields_the_server_sends() -> None:
    problems = []
    for page in SITE_PAGES:
        for method, path, body, where in _responses(page):
            operation = _operation(method, path.rstrip("/"))
            answers = operation["responses"] if operation else {}
            good = next((answer for code, answer in answers.items() if code.startswith("2")), {})
            schema = good.get("content", {}).get("application/json", {}).get("schema")
            # An example may leave fields out; it may not invent them.
            found = _mismatches(body, schema) if schema else []
            problems += [f"{where}: {method} {path}: {p}" for p in found if " needs " not in p]
    _report(problems)


# MCP


@cache
def _tools() -> dict[str, dict[str, Any]]:
    async def listed() -> dict[str, dict[str, Any]]:
        tools = await create_mcp_server().list_tools()
        return {
            tool.name: getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", {})
            for tool in tools
        }

    return asyncio.run(listed())


def test_every_mcp_tool_has_a_page_that_lists_its_real_arguments() -> None:
    interfaces: dict[str, set[str]] = {}
    for page in SITE_PAGES:
        for fence in _fences(page):
            for name, body in re.findall(
                r"interface (\w+)Input \{\n(.*?)\n\}", fence.text, re.DOTALL
            ):
                tool = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
                interfaces[tool] = set(re.findall(r"^  (\w+)\??:", body, re.MULTILINE))
    problems = []
    for tool, schema in _tools().items():
        real = set(schema.get("properties", {}))
        shown = interfaces.pop(tool, None)
        if shown is None:
            problems.append(f"{tool}: no page has `interface {tool.title().replace('_', '')}Input`")
        elif shown != real:
            problems.append(
                f"{tool}: invented {shown - real or '{}'}, missing {real - shown or '{}'}"
            )
    _report([*problems, *(f"{tool}: no such tool" for tool in interfaces)])


def test_every_mcp_request_in_an_example_is_valid() -> None:
    problems = []
    seen = 0
    for page in PAGES:
        for fence in _fences(page):
            request = _json(fence.text) if fence.language == "json" else None
            if not isinstance(request, dict) or "arguments" not in request:
                continue
            seen += 1
            where = f"{_name(page)}:{fence.line}: {request.get('name')}"
            schema = _tools().get(request.get("name", ""))
            if schema is None:
                problems.append(f"{where} is not a tool")
                continue
            invented = set(request["arguments"]) - set(schema.get("properties", {}))
            problems += [f"{where} has no {argument}" for argument in sorted(invented)]
            problems += [
                f"{where}: {error.message}"
                for error in Draft202012Validator(schema).iter_errors(request["arguments"])
            ]
    _report(problems)
    assert seen


def test_every_mcp_call_in_an_example_is_valid() -> None:
    problems = []
    for page in PAGES:
        for fence in _fences(page):
            if fence.language not in {"python", "py"}:
                continue
            try:
                tree = ast.parse(fence.text)
            except SyntaxError as error:
                problems.append(f"{_name(page)}:{fence.line}: not Python: {error.msg}")
                continue
            if not any(f"{tool}(" in fence.text for tool in _tools()) or "import " in fence.text:
                continue
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                where = f"{_name(page)}:{fence.line}: {node.func.id}"
                schema = _tools().get(node.func.id)
                if schema is None:
                    problems.append(f"{where} is not a tool")
                    continue
                given = {keyword.arg for keyword in node.keywords if keyword.arg}
                problems += [f"{where} has no {arg}" for arg in given - set(schema["properties"])]
                missing = set(schema.get("required", [])) - given
                if missing and not node.args:
                    problems.append(f"{where} needs {missing}")
    _report(problems)


# Settings


@cache
def _settings() -> dict[str, Any]:
    """Every environment variable the server reads through a settings class, and its default."""
    found: dict[str, Any] = {}
    # The server's own class comes last, so its default is the one that counts.
    for owner in (CoreConfig, Settings):
        for name, field in owner.model_fields.items():
            alias = field.validation_alias
            names = [str(choice) for choice in getattr(alias, "choices", [alias] if alias else [])]
            default = field.get_default(call_default_factory=True)
            for variable in names or [f"SIBYL_{name.upper()}"]:
                found[variable.upper()] = default
    return found


@cache
def _source_text() -> str:
    folders = ("apps", "packages", "charts", "infra", "tools", "hooks", ".github", "benchmarks")
    suffixes = {".py", ".ts", ".tsx", ".mjs", ".js", ".yaml", ".yml", ".sh", ".j2", ".tpl", ".ps1"}
    files = [ROOT / "install.sh", ROOT / "setup-dev.sh", *ROOT.glob("*.yml"), *ROOT.glob(".env*")]
    for folder in folders:
        files += [
            path
            for path in (ROOT / folder).rglob("*")
            if path.suffix in suffixes
            and not {"node_modules", ".venv", ".next", "tests"} & set(path.parts)
        ]
    return "\n".join(path.read_text(errors="ignore") for path in files if path.is_file())


def test_every_setting_a_page_names_is_read_somewhere() -> None:
    # Built from a name at run time, a shell variable in an example, and one a page retires.
    built = re.compile(r"SIBYL_LLM_[A-Z_]+|SIBYL_SOURCE_IMPORT_IMAP_\w+")
    examples = {"SIBYL_TOKEN", "SIBYL_API_KEY", "SIBYL_NATIVE_WRITE"}
    problems = []
    for page in PAGES:
        text = page.read_text()
        # A provider entry names the variable that holds its secret, so the page chooses the name.
        chosen = set(re.findall(r"_env: (SIBYL_\w+)", text))
        for variable in set(re.findall(r"\bSIBYL_[A-Z0-9_]*[A-Z0-9]\b(?![*_])", text)):
            if variable in {*_settings(), *examples, *chosen} or built.fullmatch(variable):
                continue
            if not re.search(rf"\b{variable}\b", _source_text()):
                problems.append(f"{_name(page)}: nothing reads {variable}")
    _report(problems)


def _shown_default(value: Any) -> set[str]:
    """The ways a page may write a default."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    shown = {str(value)}
    if value is None or value is PydanticUndefined or value in ("", [], {}, ()):
        shown = {"", "[]"}
    elif isinstance(value, BaseModel):
        shown = {"{}"}
    elif isinstance(value, bool):
        shown = {str(value).lower(), "1" if value else "0"}
    elif isinstance(value, float) and value.is_integer():
        shown = {str(value), str(int(value))}
    elif isinstance(value, list | tuple | set):
        shown = {",".join(map(str, value)), json.dumps(list(value))}
    home = {text.replace(str(Path.home()), "~") for text in shown}
    return shown | home | ({f"./{value}"} if isinstance(value, Path) else set())


def _defaults(page: Path) -> list[tuple[str, str]]:
    """The settings, with the default shown, in every table that has a Default column."""
    rows: list[tuple[str, str]] = []
    header: list[str] = []
    for line in _prose(page).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|"):
            header = []
        elif not header:
            header = cells
        elif len(header) > 1 and header[1] == "Default":
            name = re.fullmatch(r"`(SIBYL_\w+)`", cells[0])
            default = re.fullmatch(r"`([^`]*)`|\([^)]*\)", cells[1])
            if name and default:
                rows.append((name[1], default[1] or ""))
    return rows


def test_every_default_in_the_settings_reference_is_the_real_one() -> None:
    problems = []
    for page in SITE_PAGES:
        for variable, default in _defaults(page):
            if variable not in _settings() or (not default and _settings()[variable]):
                continue
            real = _shown_default(_settings()[variable])
            if default.replace(",", "") not in {shown.replace(",", "") for shown in real}:
                problems.append(f"{_name(page)}: {variable} is {real}, not {default!r}")
    _report(problems)
    compared = {variable for variable, _ in _defaults(DOCS / "deployment/environment.md")}
    assert len(compared & set(_settings())) > len(_settings()) // 2


def test_the_settings_reference_covers_every_setting() -> None:
    reference = (DOCS / "deployment/environment.md").read_text()
    assert [name for name in _settings() if f"`{name}`" not in reference] == []


# Helm


@cache
def _values(chart: str) -> dict[str, Any]:
    return yaml.safe_load((ROOT / "charts" / chart / "values.yaml").read_text())


def _unknown_values(shown: Any, real: Any, at: str = "") -> list[str]:
    """Paths a values example sets that the chart's own values never mention."""
    if not isinstance(shown, dict) or not isinstance(real, dict) or not real:
        return []
    problems = []
    for key, value in shown.items():
        if key not in real:
            problems.append(f"{at}{key}")
        else:
            problems += _unknown_values(value, real[key], f"{at}{key}.")
    return problems


FREE_MAPS = re.compile(
    r"(annotations|labels|nodeSelector|resources|env|securityContext|limits)\b", re.I
)


def test_every_helm_value_a_page_sets_exists_in_a_chart() -> None:
    charts = {chart: _values(chart) for chart in ("sibyl", "surrealdb")}
    problems = []
    for page in PAGES:
        for fence in _fences(page):
            where = f"{_name(page)}:{fence.line}"
            shown: list[Any] = []
            if fence.language in {"yaml", "yml"}:
                documents = [doc for doc in yaml.safe_load_all(fence.text) if isinstance(doc, dict)]
                tops = {key for values in charts.values() for key in values}
                other = {"kind", "apiVersion", "services", "jobs"}
                shown = [doc for doc in documents if not other & set(doc) and set(doc) & tops]
            for path in re.findall(r"--set(?:-string)?[ =]['\"]?([\w.\[\]]+)=", fence.text):
                node: Any = {}
                for part in reversed(re.sub(r"\[\d+\]", "", path).split(".")):
                    node = {part: node}
                shown.append(node)
            for values in shown:
                unknown = [
                    [path for path in _unknown_values(values, real) if not FREE_MAPS.search(path)]
                    for real in charts.values()
                ]
                problems += [f"{where}: no value {path}" for path in min(unknown, key=len)]
    _report(problems)


# Everything else a reader copies


@pytest.mark.parametrize("language", ["json", "yaml", "toml"])
def test_every_data_example_parses(language: str) -> None:
    parse = {"json": _json, "yaml": lambda t: list(yaml.safe_load_all(t)), "toml": tomllib.loads}
    problems = []
    for page in PAGES:
        for fence in _fences(page):
            if fence.language == language:
                try:
                    parse[language](fence.text)
                except Exception as error:
                    first = str(error).splitlines()[0]
                    problems.append(f"{_name(page)}:{fence.line}: {first}")
    _report(problems)


@cache
def _moon_tasks() -> dict[str, set[str]]:
    workspace = yaml.safe_load((ROOT / ".moon/workspace.yml").read_text())["projects"]
    sources = workspace.get("sources", workspace)
    shared = {
        task
        for path in (ROOT / ".moon").glob("tasks/**/*.yml")
        for task in (yaml.safe_load(path.read_text()).get("tasks") or {})
    }
    tasks: dict[str, set[str]] = {}
    for project, folder in sources.items():
        config = ROOT / folder / "moon.yml"
        own = yaml.safe_load(config.read_text()).get("tasks") if config.exists() else None
        tasks[project] = shared | set(own or {})
    return tasks


def test_every_moon_task_a_page_runs_exists() -> None:
    tasks = _moon_tasks()
    everywhere = set().union(*tasks.values())
    problems = []
    for page in PAGES:
        for line in re.findall(r"moon run ([^\n`#|&;]+)", page.read_text()):
            for position, target in enumerate(line.split(" -- ")[0].split()):
                match = re.fullmatch(r"(?:([\w-]*):)?([\w-]+)", target)
                # A bare word after the first target is the rest of a sentence.
                if not match or target.startswith("-") or (position and ":" not in target):
                    break
                known = tasks.get(match[1] or "root", set()) if match[1] != "" else everywhere
                if match[2] not in known:
                    problems.append(f"{_name(page)}: moon has no {target}")
    _report(problems)


def test_every_repository_path_a_page_names_exists() -> None:
    top = "apps|packages|tools|charts|infra|skills|hooks|benchmarks|docs|\\.github|\\.moon"
    problems = []
    for page in PAGES:
        for path in re.findall(rf"`((?:{top})/[\w./@-]+)`", _prose(page)):
            if re.search(r"cache|dist|results|\.\.\.", path):
                continue
            if not (ROOT / path).exists() and not (page.parent / path).exists():
                problems.append(f"{_name(page)}: there is no {path}")
    _report(problems)


def test_longmemeval_v2_release_runbook_names_both_embedding_processes() -> None:
    runbook = (Path(__file__).parents[2] / "docs" / "testing" / "longmemeval-v2.md").read_text(
        encoding="utf-8"
    )

    normalized = " ".join(runbook.split())
    assert "moon run api:serve-local-embeddings" in runbook
    assert "moon run api:worker-local-embeddings" in runbook
    assert "Do not use the ordinary API and worker tasks here" in normalized
    assert "up -d surrealdb-eval redis" in normalized
    assert "SIBYL_REDIS_PORT=6393" in runbook
