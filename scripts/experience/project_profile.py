"""Propose build, app ID, launch and test values from a checkout, without running it (A02).

``load_request(root)`` reads a bounded set of files. ``evaluate(request)`` decides from that
text alone. One rule covers everything: a value is proposed only when the files state it
literally in a place this module understands. Any other statement that could change the value
goes to ``review`` with the fields it withholds. Nothing is guessed from a name.

The Gradle rules (order of suffixes, flavor dimensions, ``initWith``, namespace fallback)
follow the Android Gradle Plugin 8.9.1 sources.
"""

from __future__ import annotations

import os
import re
from itertools import product
from pathlib import Path
from posixpath import dirname, join, normpath
from typing import Any, Iterable, Iterator, NamedTuple
from xml.etree import ElementTree

from scripts.suite_io import MIB, decode, encode, persist, read, sha

from .contracts import SCHEMA_VERSION, is_relative_path
from .credential_text import shows_credential

MAX_FILE_BYTES = MIB
MAX_SCRIPT_CHARS = MIB // 4
MAX_TOTAL_BYTES = 8 * MIB
MAX_FILES = 2_000
MAX_ENTRIES = 100_000
MAX_DEPTH = 12
MAX_VARIANTS = 500
MAX_NESTING = 64
MAX_READS = 1_000_000  # Every apply reads its whole statement again. A real script needs a few thousand reads.

MANIFEST = "AndroidManifest.xml"
READ = {"settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts", MANIFEST,
        "package.json", "app.json"}
APP_CONFIGS = {f"app.config.{suffix}" for suffix in ("js", "cjs", "mjs", "ts", "cts", "mts", "json")}
LOCKS = {"package-lock.json": "npm", "yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm", "bun.lock": "bun", "bun.lockb": "bun"}
# Folders of a Gradle source set. They hold no project files.
SOURCE_FOLDERS = {"aidl", "assets", "cpp", "java", "jniLibs", "kotlin", "res", "resources"}
PRESENT = {"gradlew", "buildSrc", *APP_CONFIGS, *LOCKS}
NOT_SEARCHED = ("Pods", "__pycache__", "build", "dist", "node_modules", "out", "target")

FIELDS = ("variant", "application_id", "launch_component", "build_args", "test_args")
IDENTITY = ("application_id", "launch_component")
COMMANDS = ("build_args", "test_args")
REASONS = {
    "application_id_missing": "No literal applicationId or namespace was found.",
    "application_plugin_unknown": "The files do not say literally whether this module builds an app.",
    "build_script_syntax": "The script could not be read safely.",
    "computed_include": "The included module is computed when Gradle runs.",
    "computed_value": "The value is computed when Gradle runs.",
    "conditional_include": "The module is included only under a condition, so the plain command may not find it.",
    "credential_like_value": "The command looks like it contains a credential and is not shown.",
    "declared_elsewhere": "This statement can change the value from a place that is not read literally.",
    "dynamic_app_config": "The app configuration is a program or a second file. It can change the package.",
    "expo_gradle_mismatch": "app.json and the Gradle project declare different application IDs. The Gradle value is used.",
    "flavor_dimension": "The flavor dimensions do not match the flavors, so the variants are unknown.",
    "included_script": "The included script is not read. It can change every value that is read here.",
    "init_with": "The source of initWith cannot be followed literally.",
    "invalid_application_id": "The literal value is not a valid Android package or suffix.",
    "invalid_json": "The file is not strict JSON in the expected shape.",
    "manifest_location": "The manifest can come from another place or is changed by the build.",
    "manifest_missing": "The module has no src/main/AndroidManifest.xml.",
    "manifest_overlay": "The manifest of this variant can change the launch activity.",
    "manifest_placeholder": "The manifest value is filled in by the build.",
    "manifest_unreadable": "The manifest is not plain, well-formed XML.",
    "manifest_value": "The manifest value is missing or is not literal.",
    "module_not_found": "The included module has no build file at this path.",
    "namespace_missing": "A relative activity name needs a literal namespace.",
    "native_project_not_generated": "There is no android project yet, so there are no variants, activity or Gradle commands.",
    "no_launcher": "No enabled activity has a MAIN and LAUNCHER filter.",
    "not_included": "No settings file includes this build file. It was not read.",
    "not_read": "The path is a link, is too deep or could not be read.",
    "other_plugin": "This plugin was not checked. It can add flavors or change values.",
    "outside_root": "The path leaves the selected root.",
    "package_manager_unclear": "No single package manager is declared, so there is no command.",
    "package_not_declared": "app.json has no literal expo.android.package.",
    "project_build_code": "The checkout has a buildSrc folder. Helpers that a script calls from it are not read.",
    "project_dir": "The module path, name or build file is set in a way that is not read literally.",
    "project_plugin": "The plugin can come from this checkout. It can add flavors or change values.",
    "script_name": "The script name cannot be passed safely as an argument.",
    "several_launchers": "More than one activity can start the app.",
    "two_build_files": "A Groovy and a Kotlin script exist for the same project.",
    "unsupported_statement": "This statement can add or change a variant in a way that is not read literally.",
    "variant_filter": "A filter can remove variants.",
    "version_catalog": "The value comes from a version catalog, which is not resolved.",
    "wrapper_missing": "There is no gradlew next to the settings file, so there is no command.",
}

_KEYS = {"schema", "files", "present", "skipped", "variant", "module"}
_SKIP_REASONS = {"symlink", "too_deep", "unreadable"}
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
_CLASS = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", re.ASCII)
_MODULE = re.compile(r":?[A-Za-z0-9_][A-Za-z0-9_.-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)*")
_SCRIPT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/@-]*")
_PACKAGE_MANAGER = re.compile(r"(npm|pnpm|yarn|bun)@[0-9][0-9A-Za-z.+-]*")

_APP_PLUGIN = "com.android.application"
_OTHER_PLUGINS = {"com.android.library": "library", "com.android.test": "test",
                  "com.android.dynamic-feature": "dynamic_feature", "com.android.asset-pack": "asset_pack",
                  "com.android.kotlin.multiplatform.library": "library"}
# Next to a plugin that is not known, any of these can mean that the module builds an app.
_ANDROID_WORD = re.compile(r"android(?:[A-Z]\w*)?|applicationId(?:Suffix)?"
                           r"|(?:App|Application|ApplicationAndroidComponents|Base|BaseAppModule|Common)Extension")
# Published plugins that do not add flavors or set an application ID.
_KNOWN_PLUGIN = re.compile(
    r"(?:com\.android|androidx|com\.facebook\.react|com\.google\.(?:android|dagger|devtools|firebase|gms|protobuf)"
    r"|org\.gradle|org\.jetbrains\.(?:compose|kotlin|kotlinx))(?:\..+)?|com\.gradle\.(?:develocity|enterprise)"
    r"|expo-(?:autolinking|autolinking-settings|root-project)|kotlinx-serialization"
    r"|kotlin(?:-(?:allopen|android|android-extensions|jpa|kapt|lombok|multiplatform|noarg|parcelize|sam-with-receiver|spring))?"
    r"|java(?:-library)?|application|base|idea|maven-publish|signing|jacoco")


class _Syntax(ValueError):
    pass


# --- Gradle text as tokens and statements ------------------------------------

class Token(NamedTuple):
    kind: str  # id, str, num, op or nl
    value: str | None  # None marks a string that is computed or escaped
    line: int
    index: int


class Block(list):
    """The statements between two braces. A statement is a list of tokens and blocks."""

    size = 0  # Tokens inside, also in nested blocks.


_LEXEME = re.compile(
    r"(?P<skip>[ \t\r\f\ufeff]+|\\\r?\n|//[^\n]*)|(?P<nl>\n)|(?P<id>[A-Za-z_$][\w$]*)|(?P<num>\d\w*(?:\.\d\w*)?)"
    r"|(?P<op>->|\?\.|\?:|::|\.\.|&&|\|\||\+\+|--|[-=!<>+*/%]=|[-+*/%=<>!?:.,;&|^~@()\[\]{}])")
_COMMENT_EDGE = re.compile(r"/\*|\*/")
_JOINS_AFTER = {"=", "+=", ",", ":", ".", "?.", "?:", "::"}
_JOINS_BEFORE = {".", "?.", "?:", "::", "=", "+=", "+", "-", "*", "/", "%", "?", ":", ",", "&&", "||", "==", "!=", "{"}
_CLOSING = {")": "(", "]": "["}


def _string(text: str, start: int, kotlin: bool, depth: int = 0) -> tuple[str | None, int]:
    quote = text[start]
    mark = quote * 3 if text.startswith(quote * 3, start) else quote
    literal = not (kotlin and quote == "'")
    first = position = start + len(mark)
    while not text.startswith(mark, position):
        char = text[position:position + 1]
        if not char or (char == "\n" and len(mark) == 1):
            raise _Syntax
        if char == "\\" and not (kotlin and len(mark) == 3):
            literal, position = False, position + 2
        elif char == "$" and quote == '"':
            literal, position = False, position + 1
            if text.startswith("{", position):
                position = _interpolation(text, position + 1, kotlin, depth + 1)
        else:
            position += 1
    return (text[first:position] if literal else None), position + len(mark)


def _interpolation(text: str, position: int, kotlin: bool, depth: int) -> int:
    if depth > 16:
        raise _Syntax
    braces = 1
    while braces:
        char = text[position:position + 1]
        if not char:
            raise _Syntax
        if char in "\"'":
            position = _string(text, position, kotlin, depth)[1]
            continue
        braces += (char == "{") - (char == "}")
        position += 1
    return position


def _comment(text: str, position: int, nested: bool) -> int:
    depth = 0
    while True:
        edge = _COMMENT_EDGE.search(text, position)
        if edge is None:
            raise _Syntax
        position = edge.end()
        depth = depth + 1 if edge[0] == "/*" and (nested or not depth) else depth - (edge[0] == "*/")
        if not depth:
            return position


def _slashy(text: str, start: int) -> int:
    end = re.compile(r"(?:\\.|[^\\/])*/", re.DOTALL).match(text, start + 1)
    if end is None or "${" in end[0]:
        raise _Syntax
    return end.end()


def _lex(text: str, kotlin: bool) -> list[Token]:
    if len(text) > MAX_SCRIPT_CHARS:
        raise _Syntax
    tokens: list[Token] = []
    line, position = 1, 0
    if text.startswith("#!"):
        position = text.find("\n") if "\n" in text else len(text)
    while position < len(text):
        start, char, last = position, text[position], tokens[-1] if tokens else None
        kind, value = "str", None
        if text.startswith("/*", start):
            position = _comment(text, start, kotlin)
            kind = "skip"
        elif char in "\"'":
            value, position = _string(text, start, kotlin)
        elif char == "`" and kotlin:
            position = text.find("`", start + 1) + 1
            if not position:
                raise _Syntax
            kind, value = "id", text[start + 1:position - 1]
        elif not kotlin and (text.startswith("$/", start) or (
                char == "/" and text[start:start + 2] != "//" and last is not None and last.kind == "id"
                and text[start - 1] in " \t" and text[start + 1:start + 2] not in {" ", "\t", "="})):
            raise _Syntax  # Division and a slash-quoted string look the same here.
        elif not kotlin and char == "/" and text[start:start + 2] != "//" and (
                last is None or last.kind == "nl" or (last.kind == "op" and last.value not in {")", "]", "}"})):
            position = _slashy(text, start)
        else:
            match = _LEXEME.match(text, start)
            if match is None:
                raise _Syntax
            kind, value, position = str(match.lastgroup), match[0], match.end()
        if kind != "skip" and not (kind == "nl" and last is not None and last.kind == "nl"):
            tokens.append(Token(kind, value, line, len(tokens)))
        line += text.count("\n", start, position)
    return tokens


def _is(item: Any, *values: str) -> bool:
    return isinstance(item, Token) and item.kind in {"id", "op"} and item.value in values


def _size(statement: list) -> int:
    return sum(item.size + 1 if isinstance(item, Block) else 1 for item in statement)


def _parse(tokens: list[Token]) -> Block:
    frames: list[tuple[Block, list, list]] = [(Block(), [], [])]

    def end_statement() -> None:
        if frames[-1][1]:
            frames[-1][0].append(list(frames[-1][1]))
            frames[-1][1].clear()

    for token in tokens:
        _, current, brackets = frames[-1]
        if token.kind == "nl":
            following = tokens[token.index + 1] if token.index + 1 < len(tokens) else None
            joined = current and not _is(current[0], "import", "package") and (
                _is(current[-1], *_JOINS_AFTER) or _is(following, *_JOINS_BEFORE))
            if not brackets and not joined:
                end_statement()
        elif _is(token, ";") and not brackets:
            end_statement()
        elif _is(token, "{"):
            if len(frames) > MAX_NESTING:
                raise _Syntax
            frames.append((Block(), [], []))
        elif _is(token, "}"):
            if brackets or len(frames) == 1:
                raise _Syntax
            end_statement()
            block = frames.pop()[0]
            block.size = sum(map(_size, block))
            frames[-1][1].append(block)
        else:
            if _is(token, "(", "["):
                if len(brackets) >= MAX_NESTING:
                    raise _Syntax
                brackets.append(token.value)
            elif _is(token, ")", "]") and (not brackets or brackets.pop() != _CLOSING[str(token.value)]):
                raise _Syntax
            current.append(token)
    if len(frames) != 1 or frames[0][2]:
        raise _Syntax
    end_statement()
    return frames[0][0]


def _statements(block: Block) -> Iterator[list]:
    for statement in block:
        yield statement
        for item in statement:
            if isinstance(item, Block):
                yield from _statements(item)


def _strings(items: list) -> list[str] | None:
    """Read ``'a', 'b'`` or ``('a', 'b')``. Anything that is not a literal gives None."""
    if len(items) > 1 and _is(items[0], "(") and _is(items[-1], ")"):
        items = items[1:-1]
        if items and _is(items[-1], ","):
            items = items[:-1]
    values = [item.value for item in items[::2] if isinstance(item, Token) and item.kind == "str" and item.value is not None]
    if len(items) % 2 == 0 or len(values) != len(items[::2]) or not all(_is(item, ",") for item in items[1::2]):
        return None
    return values


def _value(items: list) -> str | None:
    values = _strings(items[1:] if items and _is(items[0], "=") else items)
    return values[0] if values is not None and len(values) == 1 else None


def _list(items: list) -> list[str] | None:
    if len(items) > 1 and _is(items[0], "[") and _is(items[-1], "]"):
        return _strings(items[1:-1])
    if len(items) > 1 and _is(items[0], "listOf", "mutableListOf") and _is(items[1], "("):
        return _strings(items[1:])
    return _strings(items) if len(items) == 1 else None


# --- Review entries and one Gradle script --------------------------------------

class _Review(list):
    def __init__(self) -> None:
        super().__init__()
        self.seen: set[tuple] = set()

    def add(self, reason: str, file: str, *, line: int | None = None, build: str | None = None,
            module: str | None = None, part: str | None = None, subject: str | None = None,
            withholds: tuple[str, ...] = ()) -> None:
        key = (file, line, build, module, part, subject, reason, withholds)
        if key not in self.seen:
            self.seen.add(key)
            self.append({"file": file, "line": line, "build": build, "module": module, "part": part, "subject": subject,
                         "reason": reason, "detail": REASONS[reason], "withholds": list(withholds)})

    def applying(self, build: str, module: str | None, parts: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        return [entry for entry in self if entry["build"] == build and entry["module"] in (None, module)
                and (entry["part"] is None or entry["part"] in parts)]


class _Script:
    """One parsed script, the scope of its review entries and the tokens already understood."""

    def __init__(self, path: str, text: str, review: _Review, build: str, module: str | None):
        self.path, self.review, self.build, self.module = path, review, build, module
        self.kotlin = path.endswith(".kts")
        self.tokens = _lex(text, self.kotlin)
        self.block = _parse(self.tokens)
        self.braces = {token.index for token in self.tokens if _is(token, "{")}
        self.understood: set[int] = set()

    def note(self, token: Token, reason: str, withholds: tuple[str, ...], part: str | None = None) -> None:
        self.understood.add(token.index)
        self.review.add(reason, self.path, line=token.line, build=self.build, module=self.module, part=part,
                        subject=token.value if token.kind == "id" else None, withholds=withholds)

    def literal(self, statement: list, valid: Any, withholds: tuple[str, ...], part: str | None = None) -> str | None:
        """Read the value after the first token, or send the statement to review."""
        self.understood.add(statement[0].index)
        value = _value(statement[1:])
        if value is not None and valid(value):
            return value
        reason = "invalid_application_id" if value is not None else (
            "version_catalog" if any(_is(item, "libs") for item in statement) else "computed_value")
        self.note(statement[0], reason, withholds, part)
        return None

    def following(self, token: Token) -> Token | None:
        rest = self.tokens[token.index + 1:token.index + 3]
        return rest[1] if len(rest) == 2 and rest[0].kind == "nl" and _is(rest[1], *_JOINS_BEFORE) else (
            rest[0] if rest else None)


_ID_NAMES = {"applicationId", "setApplicationId", "applicationIdSuffix", "setApplicationIdSuffix"}
_WATCHED = {
    **dict.fromkeys((*_ID_NAMES, "namespace", "setNamespace"), ("declared_elsewhere", IDENTITY)),
    **dict.fromkeys(("productFlavors", "buildTypes", "flavorDimensions", "setFlavorDimensions", "dimension",
                     "setDimension"), ("declared_elsewhere", FIELDS)),
    **dict.fromkeys(("variantFilter", "beforeVariants"), ("variant_filter", FIELDS)),
    "defaultConfig": ("declared_elsewhere", IDENTITY),
    "initWith": ("init_with", IDENTITY),
    "testBuildType": ("declared_elsewhere", ("test_args",)),
    **dict.fromkeys(("srcFile", "setRoot", "addStaticManifestFile", "addGeneratedManifestFile", "MERGED_MANIFEST"),
                    ("manifest_location", ("launch_component",))),
}
# Whoever holds one of these can add to it or change it later, under another name.
_REFERENCES = {"productFlavors", "buildTypes", "flavorDimensions", "MERGED_MANIFEST"}
# These methods visit or read what exists. IDs that are set inside them are found on their own.
_VISITORS = {"all", "any", "configureEach", "each", "every", "forEach", "matching", "whenObjectAdded", "withType"}
_READERS = _VISITORS | {"debug", "findByName", "getByName", "named", "names", "release", "size"}
# A script that uses one of these can change another project of the build.
_OTHER_PROJECTS = {"afterProject", "allprojects", "beforeProject", "childProjects", "findProject", "getAllprojects",
                   "getChildProjects", "getParent", "getRootProject", "getSubprojects", "parent", "projectsEvaluated",
                   "subprojects"}
_ROOT_VALUES = {"buildDir", "ext", "extra", "file", "files", "findProperty", "group", "hasProperty", "layout", "libs", "name",
                "path", "projectDir", "properties", "property", "rootDir", "version"}
_KEYWORDS = {"catch", "do", "else", "finally", "for", "if", "static", "synchronized", "try", "while"}


def _changes_other_projects(script: _Script) -> bool:
    """Tell whether the script can reach a project other than its own, apart from depending on it."""
    dependencies: list[bool] = []
    tokens = script.tokens
    for token in tokens:
        following, before = script.following(token), tokens[token.index - 1] if token.index else None
        if _is(token, "{"):
            dependencies.append(_is(before, "dependencies") or any(dependencies[-1:]))
        elif _is(token, "}"):
            dependencies.pop()
        elif token.kind != "id":
            continue
        elif token.value in _OTHER_PROJECTS:
            return True
        elif token.value == "rootProject":
            name = tokens[following.index + 1] if following and following.index + 1 < len(tokens) else None
            if not _is(following, ".", "?.") or not _is(name, *_ROOT_VALUES):
                return True
        elif token.value == "project" and _is(following, "("):
            # A dependency is project(':x') or project(path: ':x', configuration: 'y') and nothing after it.
            call = tokens[token.index:token.index + 12]
            end = next((at for at, item in enumerate(call) if _is(item, ")")), len(call))
            if not any(dependencies[-1:]) or end + 1 >= len(call) or _is(call[end + 1], "{", "."):
                return True
    return False


def _check_leftovers(script: _Script) -> None:
    """Report every statement that can change a value and was not understood."""
    source_sets = any(_is(token, "sourceSets") for token in script.tokens)
    for token in script.tokens:
        if token.index in script.understood:
            continue
        if token.kind == "str" and (token.value in _ID_NAMES or token.value in _REFERENCES):
            script.note(token, "declared_elsewhere", IDENTITY if token.value in _ID_NAMES else FIELDS)
        following = script.following(token)
        if source_sets and _is(token, "root") and following is not None and (
                following.kind == "str" or _is(following, "=", "(")):
            script.note(token, "manifest_location", ("launch_component",))
        if token.kind != "id" or token.value not in _WATCHED:
            continue
        if token.value not in _REFERENCES and (
                following is None or following.kind == "nl" or _is(following, ",", ")", "]", "}", ";")):
            continue  # The value is only read here.
        if token.value == "defaultConfig" and (_is(following, ".", "?.") or token.index + 1 in script.braces):
            continue  # IDs that are set inside are found on their own.
        if token.value in {"productFlavors", "buildTypes"} and _is(following, ".", "?.") and _is(
                script.tokens[following.index + 1] if following.index + 1 < len(script.tokens) else None, *_READERS):
            continue
        script.note(token, *_WATCHED[str(token.value)])


def _applied_plugins(script: _Script) -> list[tuple[Token, str | None, bool]]:
    """List applied plugins as (token, literal ID or None, from a catalog). Report included scripts."""
    found: list[tuple[Token, str | None, bool]] = []

    def add(token: Token, items: list) -> None:
        found.append((token, _value(items), any(_is(item, "libs") for item in items)))

    declared = [statement[1] for statement in script.block
                if len(statement) == 2 and _is(statement[0], "plugins") and isinstance(statement[1], Block)]
    for block in declared:
        for statement in block:
            head = statement[0]
            if not isinstance(head, Token):
                continue
            tail = [item.value for item in statement if isinstance(item, Token)]
            if any(tail[at:at + size] == words for words, size in ((["apply", "false"], 2), (["apply", "(", "false"], 3))
                   for at in range(len(tail))):
                continue
            cut = next((at for at, item in enumerate(statement) if at and _is(item, "apply", "version", ".")), len(statement))
            if _is(head, "kotlin") and _value(statement[1:cut]) is not None:
                found.append((head, f"org.jetbrains.kotlin.{_value(statement[1:cut])}", False))
            elif _is(head, "id"):
                literal = _value(statement[1:cut])
                found.append((head, literal, literal is None and "libs" in tail))
            elif len(statement) == 1 and head.kind == "id":
                found.append((head, head.value, False))
            else:
                found.append((head, None, "libs" in tail))
    inside = {id(statement) for block in declared for statement in _statements(block)}
    reads = 0
    for statement in _statements(script.block):
        calls = [at for at, item in enumerate(statement) if _is(item, "apply")] if id(statement) not in inside else []
        reads += len(calls) * _size(statement) if calls else 0
        if calls and reads > MAX_READS:  # Reading the rest could take minutes.
            script.note(statement[calls[0]], "included_script", FIELDS)
            found.append((statement[calls[0]], None, False))
            continue
        for at in calls:
            item, rest = statement[at], statement[at + 1:]
            wrapped = bool(rest) and _is(rest[0], "(") and _is(rest[-1], ")")
            named = rest[1:-1] if wrapped else rest
            if len(named) > 1 and _is(named[0], "from", "plugin") and _is(named[1], ":", "="):
                if _is(named[0], "from"):
                    script.note(item, "included_script", FIELDS)
                else:
                    add(item, named[2:])
            elif at > 1 and _is(statement[at - 1], ".", "?.") and _receiver(statement[:at - 1]) in _PLUGIN_HOLDERS:
                add(item, rest)
            elif rest and isinstance(rest[0], Block) and (
                    not script.kotlin or _on_a_project(statement[:at]) or _names_a_script(rest)):
                if _mentions(rest, "from"):
                    script.note(item, "included_script", FIELDS)
                for inner in rest[0]:
                    if _is(inner[0], "plugin"):
                        add(inner[0], inner[1:])
                    elif _adds_a_plugin(inner, script.kotlin):  # apply { if (ci) plugin("x") }
                        found.append((item, None, False))
            elif rest and not isinstance(rest[0], Block):
                if _mentions(rest, "from"):  # apply(mapOf("from" to "x.gradle")) or apply to: project, from: 'x.gradle'
                    script.note(item, "included_script", FIELDS)
                elif at == 0 or _mentions(rest, "plugin") or _is(rest[0], "<") or _applies(statement, at):
                    found.append((item, None, False))
            elif at and _is(statement[at - 1], "::", "&") and _applies(statement, at):  # val add = pluginManager::apply
                found.append((item, None, False))
    return found


def _mentions(items: list, word: str) -> bool:
    return any(item.value == word if isinstance(item, Token) else _mentions(item, word) for item in items)


def _adds_a_plugin(items: list, kotlin: bool) -> bool:
    """Find ``plugin("x")`` and ``type(DevPlugin)`` in a block. ``type`` alone is a common name, so only a call counts."""
    return any(_adds_a_plugin(item, kotlin) if not isinstance(item, Token) else _is(item, "plugin") or (
        _is(item, "type") and isinstance(after, Token) and (_is(after, "(") or (  # Groovy needs no brackets.
            not kotlin and after.kind in {"id", "str"} and not _is(after, "as", "in", "instanceof"))))
        for item, after in zip(items, [*items[1:], None]))


def _names_a_script(items: list) -> bool:
    return any(item.kind == "str" and re.search(r"\.gradle(?:\.kts)?$", item.value or "") is not None
               if isinstance(item, Token) else _names_a_script(item) for item in items)


def _applies(statement: list, at: int) -> bool:
    """Tell a call such as ``if (x) apply(common)`` from a variable, a method or ``apply false``."""
    before, rest = statement[:at], statement[at + 1:]
    if before and _is(before[-1], "&"):
        before = before[:-1]  # Groovy writes pluginManager.&apply for pluginManager::apply.
    arguments = rest[1:] if rest and _is(rest[0], "(") else rest
    if len(arguments) > 1 and _is(arguments[1], "="):
        arguments = arguments[2:]
    if before and _is(before[-1], ".", "?.", "::"):
        return _on_a_project(before) or _receiver(before[:-1]) in _PLUGIN_HOLDERS or (  # DevPlugin().apply(project)
            bool(arguments) and _is(arguments[0], "project", "rootProject", "this") and (len(arguments) == 1 or _is(arguments[1], ")", ",")))
    if not arguments or _is(before[-1] if before else None, "def", "fun", "void") or _is(arguments[0], "false"):
        return False
    return rest[0].kind in {"id", "str"} or _is(rest[0], "(", "[")


_PROJECTS = {"PluginAware", "Project", "evaluationDependsOn", "findProject", "getProject", "getRootProject", "project", "rootProject", "this"}
_PLUGIN_HOLDERS = {"getPluginManager", "getPlugins", "pluginManager", "plugins"}


def _receiver(items: list) -> str | None:
    """Name what a call is made on: ``project`` for ``(project!!)``, ``(this as Project)`` or ``requireNotNull(project)``."""
    opened: list[int] = []
    partner: dict[int, int] = {}
    for at, item in enumerate(items):
        if _is(item, "("):
            opened.append(at)
        elif _is(item, ")"):
            partner[at] = opened.pop()
    first, end = 0, len(items)
    while end > first:
        last = items[end - 1]
        if isinstance(last, Block) or _is(last, "!", "?", ","):  # requireNotNull(project) { "message" }
            end -= 1
        elif _is(last, "also", "apply", "takeIf", "takeUnless") and end - first > 2 and _is(items[end - 2], ".", "?."):
            end -= 2  # These return what they are called on.
        elif not _is(last, ")"):
            return last.value
        else:
            start = partner[end - 1]
            name = items[start - 1] if start > first else None
            if isinstance(name, Token) and name.kind == "id" and not _is(name, "requireNotNull", "checkNotNull", "return", *_KEYWORDS):
                return name.value
            first, end = start + 1, end - 1
    return None


def _on_a_project(before: list) -> bool:
    """Tell Gradle's apply { } from Kotlin's own, as in ``tasks.jar.apply { from("raw") }``.

    A plain name can be a project, except for these three. Blocks inside them have a ``from`` that copies files.
    """
    if not before or not _is(before[-1], ".", "?.", "::"):
        return True
    end = len(before) - 2
    if end >= 0 and (_is(before[end], ")") or isinstance(before[end], Block)):
        return _receiver(before[:end + 1]) in _PROJECTS
    return end >= 0 and not _is(before[end], "distributions", "publishing", "tasks") and (
        end == 0 or not _is(before[end - 1], ".", "?.") or _is(before[end], "project", "rootProject"))


def _check_plugins(script: _Script, plugins: list[tuple[Token, str | None, bool]], local: bool) -> None:
    withheld = FIELDS if local else ()
    for token, plugin, catalog in plugins:
        if plugin is None:
            script.note(token, "version_catalog" if catalog else "computed_value", withheld)
        elif not _KNOWN_PLUGIN.fullmatch(plugin):
            script.note(token, "project_plugin" if local else "other_plugin", withheld)


# --- The android block -----------------------------------------------------------

class _Part:
    def __init__(self) -> None:
        self.application_id: str | None = None
        self.suffix: str | None = None
        self.suffix_unknown = False
        self.dimension: str | None = None


class _Android:
    def __init__(self, script: _Script):
        self.script = script
        self.blocks = 0
        self.declares_id = False
        self.namespace: str | None = None
        self.test_build_type: str | None = "debug"
        self.dimensions: list[str] = []
        self.default = _Part()
        self.flavors: dict[str, _Part] = {}
        self.build_types = {"debug": _Part(), "release": _Part()}
        for statement in script.block:
            if len(statement) == 2 and _is(statement[0], "android") and isinstance(statement[1], Block):
                self.blocks += 1
                self._body(statement[1])

    def _body(self, block: Block) -> None:
        for statement in block:
            head, rest = statement[0], statement[1:]
            only_block = len(rest) == 1 and isinstance(rest[0], Block)
            if _is(head, "namespace") and rest:
                self.namespace = self.script.literal(statement, _PACKAGE.fullmatch, ("launch_component",))
            elif _is(head, "testBuildType") and rest:
                self.test_build_type = self.script.literal(statement, _NAME.fullmatch, ("test_args",))
            elif _is(head, "flavorDimensions") and rest:
                self._dimensions(head, rest)
            elif _is(head, "defaultConfig") and only_block:
                self._part(rest[0], self.default, None)
            elif _is(head, "productFlavors", "buildTypes") and only_block:
                self.script.understood.add(head.index)
                for item in rest[0]:
                    self._element(item, self.flavors if _is(head, "productFlavors") else self.build_types)

    def _dimensions(self, head: Token, rest: list) -> None:
        self.script.understood.add(head.index)
        added = _is(rest[0], "+=")
        names = _list(rest[1:]) if added or _is(rest[0], "=") else _strings(rest)
        if names is None:
            self.script.note(head, "computed_value", FIELDS)
        else:
            self.dimensions = [*self.dimensions, *names] if added else names

    def _element(self, statement: list, parts: dict[str, _Part]) -> None:
        script = self.script
        body = statement[-1] if isinstance(statement[-1], Block) else None
        items = statement[:-1] if body is not None else statement
        if items and _is(items[0], *_VISITORS):
            return
        name, exists, lazy = None, None, False
        if body is not None and len(items) == 1 and isinstance(items[0], Token) and items[0].kind in {"id", "str"}:
            # Groovy accepts any name here. Kotlin has only the two functions for the standard build types.
            if not script.kotlin or (parts is self.build_types and _is(items[0], "debug", "release")):
                name = items[0].value
        elif len(items) == 4 and _is(items[0], "create", "register", "maybeCreate", "getByName", "named"):
            method, name = items[0].value, _value(items[1:])
            exists = {"create": False, "register": False, "maybeCreate": None}.get(str(method), True)
            lazy = method in {"register", "named"}
        if name is None or not _NAME.fullmatch(name) or name in _KEYWORDS or (exists is not None and (name in parts) != exists):
            at = next((item for item in items if isinstance(item, Token)), script.tokens[0])
            script.note(at, "unsupported_statement", FIELDS)
            return
        self._part(body or Block(), parts.setdefault(name, _Part()), name, lazy)

    def _part(self, block: Block, part: _Part, name: str | None, lazy: bool = False) -> None:
        script, flavor = self.script, name in self.flavors
        copied: Token | None = None  # An initWith of a build type whose own suffix is not known.
        for statement in block:
            head, rest = statement[0], statement[1:]
            if not rest:
                continue
            if _is(head, "applicationId") and (name is None or flavor):
                self.declares_id = True
                part.application_id = script.literal(statement, _PACKAGE.fullmatch, IDENTITY, name)
            elif _is(head, "applicationIdSuffix"):
                part.suffix, copied = script.literal(statement, _is_suffix, IDENTITY, name), None
                part.suffix_unknown = part.suffix is None
            elif _is(head, "dimension") and flavor:
                part.dimension = script.literal(statement, bool, FIELDS)
            elif _is(head, "initWith"):
                source = None if lazy or name is None or flavor else self._source(rest)
                if source is None:
                    script.note(head, "init_with", IDENTITY, name)
                    part.suffix_unknown = True
                else:
                    script.understood.update(item.index for item in statement if isinstance(item, Token))
                    part.suffix, part.suffix_unknown = source.suffix, source.suffix_unknown
                    copied = head if source.suffix_unknown else None
        if copied is not None:
            script.note(copied, "init_with", IDENTITY, name)

    def _source(self, items: list) -> _Part | None:
        """Read ``debug``, ``getByName("debug")`` or ``buildTypes.debug``, with or without parentheses."""
        if len(items) > 1 and _is(items[0], "(") and _is(items[-1], ")"):
            items = items[1:-1]
        if len(items) > 2 and _is(items[0], "buildTypes") and _is(items[1], "."):
            items = items[2:]
        if len(items) == 1 and isinstance(items[0], Token) and items[0].kind == "id":
            return self.build_types.get(str(items[0].value))
        if len(items) == 4 and _is(items[0], "getByName"):
            return self.build_types.get(str(_value(items[1:])))
        return None

    def variants(self) -> list[tuple[tuple[str, ...], str]]:
        """Combine flavors in dimension order with every build type. Empty means the dimensions do not fit."""
        dimensions: dict[str, list[str]] = {name: [] for name in self.dimensions}
        for name, part in self.flavors.items():
            # Only a single dimension is assigned to a flavor that names none.
            dimension = part.dimension or (self.dimensions[0] if len(self.dimensions) == 1 else None)
            if dimension not in dimensions:
                return []
            dimensions[dimension].append(name)
        # A dimension without a flavor here has its flavors in another place.
        if len(dimensions) != len(self.dimensions) or not all(dimensions.values()):
            return []
        groups = list(dimensions.values()) if self.flavors else []
        count = len(self.build_types)
        for group in groups:
            count *= len(group)
        if count > MAX_VARIANTS:
            raise ValueError(f"the project declares more than {MAX_VARIANTS} variants")
        return [(flavors, build_type) for flavors in product(*groups) for build_type in self.build_types]

    def application_id(self, flavors: tuple[str, ...], build_type: str) -> str | None:
        parts = [self.flavors[name] for name in flavors]
        base = next((part.application_id for part in (*parts, self.default) if part.application_id), self.namespace)
        suffixes = [part.suffix for part in (self.default, *parts, self.build_types[build_type]) if part.suffix]
        return None if base is None else base + "".join(
            suffix if suffix.startswith(".") else f".{suffix}" for suffix in suffixes)


def _is_suffix(value: str) -> bool:
    return not value or _PACKAGE.fullmatch("a" + (value if value.startswith(".") else f".{value}")) is not None


def _camel(names: tuple[str, ...]) -> str:
    return names[0] + "".join(name[:1].upper() + name[1:] for name in names[1:]) if names else ""


# --- Manifests ---------------------------------------------------------------------

_ANDROID = "{http://schemas.android.com/apk/res/android}"
_TOOLS_NODE = "{http://schemas.android.com/tools}node"
_LAUNCH_ELEMENTS = {"manifest", "application", "activity", "activity-alias", "intent-filter", "action", "category"}


class _Unclear(Exception):
    pass


def _xml(text: str) -> ElementTree.Element:
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise _Unclear("manifest_unreadable")
    try:
        root = ElementTree.fromstring(text.lstrip("\ufeff"))
    except (ElementTree.ParseError, ValueError):
        raise _Unclear("manifest_unreadable") from None
    if root.tag != "manifest":
        raise _Unclear("manifest_unreadable")
    return root


def _starts_app(element: ElementTree.Element) -> bool:
    launcher = False
    for item in element.findall("intent-filter"):
        names = {tag: {entry.get(f"{_ANDROID}name", "") for entry in item.findall(tag)} for tag in ("action", "category")}
        if any("${" in name for group in names.values() for name in group):
            raise _Unclear("manifest_placeholder")
        launcher = launcher or ("android.intent.action.MAIN" in names["action"]
                                and "android.intent.category.LAUNCHER" in names["category"])
    return launcher


def _class_name(value: str | None, namespace: str | None) -> str:
    if value and "${" in value:
        raise _Unclear("manifest_placeholder")
    if not value or not _CLASS.fullmatch(value.removeprefix(".")):
        raise _Unclear("manifest_value")
    if "." in value and not value.startswith("."):
        return value
    if namespace is None:
        raise _Unclear("namespace_missing")
    return f"{namespace}.{value.removeprefix('.')}"


def _enabled(element: ElementTree.Element | None) -> bool:
    value = "true" if element is None else element.get(f"{_ANDROID}enabled", "true")
    if value not in {"true", "false"}:
        raise _Unclear("manifest_placeholder" if "${" in value else "manifest_value")
    return value == "true"


def _activities(root: ElementTree.Element, namespace: str | None) -> list[dict[str, str | None]]:
    if not _enabled(root.find("application")):
        raise _Unclear("manifest_value")
    found = []
    for tag in ("activity", "activity-alias"):
        for element in root.iter(tag):
            if _starts_app(element) and _enabled(element):
                target = element.get(f"{_ANDROID}targetActivity")
                found.append({"name": _class_name(element.get(f"{_ANDROID}name"), namespace),
                              "alias_of": None if tag == "activity" else _class_name(target, namespace)})
    return sorted(found, key=lambda item: str(item["name"]))


def _overlay_can_change_launch(root: ElementTree.Element, launch: set[str | None], namespace: str | None) -> bool:
    if any(_TOOLS_NODE in element.attrib for element in root.iter() if element.tag in _LAUNCH_ELEMENTS):
        return True
    return any(_starts_app(element) or _class_name(element.get(f"{_ANDROID}name"), namespace) in launch
               for tag in ("activity", "activity-alias") for element in root.iter(tag))


# --- The checkout --------------------------------------------------------------------

class _Project:
    def __init__(self, request: dict[str, Any]):
        self.files: dict[str, str] = request["files"]
        self.present = set(request["present"])
        self.skipped = {item["path"] for item in request["skipped"]}
        self.review = _Review()
        self.builds: set[str] = set()
        self.claimed: set[str] = set()
        self.candidates: list[dict[str, Any]] = []
        self.other_modules: list[dict[str, Any]] = []
        # Base IDs of the app modules in each build, to compare with app.json.
        self.base_ids: dict[str, set[str | None]] = {}

    def unread(self, path: str) -> str | None:
        """Return the skipped path that hides *path*, if there is one."""
        while path:
            if path in self.skipped:
                return path
            path = dirname(path)
        return None

    def script(self, directory: str, name: str, build: str, module: str | None, *, parent: bool = False) -> _Script | None:
        """Open the one Gradle script *name* in *directory*. Report why it cannot be used.

        Settings, root and parent scripts are optional. They have no module scope, because they can change every module.
        """
        module = None if parent else module
        paths = [join(directory, file) for file in (name, f"{name}.kts")]
        found = [path for path in paths if path in self.files]
        hidden = [skipped for path in paths if (skipped := self.unread(path))]
        self.claimed.update(found)
        scope = {"build": _label(build), "module": module, "withholds": FIELDS}
        if hidden:
            self.review.add("not_read", hidden[0], **scope)
        elif len(found) > 1:
            self.review.add("two_build_files", found[0], **scope)
        elif found:
            try:
                return _Script(found[0], self.files[found[0]], self.review, _label(build), module)
            except _Syntax:
                self.review.add("build_script_syntax", found[0], **scope)
        elif module is not None:
            self.review.add("module_not_found", _label(directory), **scope)
        return None

    # Gradle builds ---------------------------------------------------------------

    def read_builds(self) -> None:
        def directories(name: str) -> set[str]:
            return {dirname(path) for path in (*self.files, *self.skipped)
                    if path.rsplit("/", 1)[-1] in {name, f"{name}.kts"}}

        self.builds = directories("settings.gradle")
        for directory in sorted(directories("build.gradle")):
            parents, parent = {directory}, directory
            while parent:
                parent = dirname(parent)
                parents.add(parent)
            if not parents & self.builds:
                self.builds.add(directory)
        for build in sorted(self.builds):
            self._read_build(build)
        for path in sorted(self.files):
            if path.rsplit("/", 1)[-1] in {"build.gradle", "build.gradle.kts"} and path not in self.claimed:
                self.review.add("not_included", path)

    def _read_build(self, build: str) -> None:
        own_code = join(build, "buildSrc")
        local = own_code in self.present or self.unread(own_code) is not None
        if local:
            self.review.add("project_build_code", own_code, build=_label(build))
        modules: dict[str, str | None] = {}
        settings = self.script(build, "settings.gradle", build, None)
        if settings is not None:
            local = local or any(_is(token, "includeBuild") for token in settings.tokens)
            _check_plugins(settings, _applied_plugins(settings), local)
            _check_leftovers(settings)
            modules = self._modules(settings, build)
        if join(build, "gradlew") not in self.present:
            self.review.add("wrapper_missing", join(build, "gradlew"), build=_label(build), withholds=COMMANDS)
        parents = _parents(modules) | {":"}
        apps = []
        for module, directory in ((":", build), *modules.items()):
            if directory is None:
                continue
            script = self.script(directory, "build.gradle", build, module, parent=module in parents)
            if script is not None and (android := self._read_module(script, module, local)) is not None:
                apps.append((script, android, module, directory))
        # Every script of the build can change an app, so the candidates come last.
        for script, android, module, directory in apps:
            self._add_candidates(script, android, module, directory)

    def _modules(self, script: _Script, build: str) -> dict[str, str | None]:
        """Map each literally included module to its directory. None means it cannot be located."""
        names: dict[str, bool] = {}
        moved: dict[str, tuple[Token, str]] = {}
        top = {id(statement) for statement in script.block}
        for statement in _statements(script.block):
            head = statement[0]
            if _is(head, "include"):
                included = _strings(statement[1:])
                if included is not None and all(_MODULE.fullmatch(name) for name in included):
                    script.understood.add(head.index)
                    for name in included:
                        name = f":{name.removeprefix(':')}"
                        names[name] = names.get(name, False) or id(statement) in top
                        if not names[name]:
                            script.review.add("conditional_include", script.path, line=head.line, build=script.build,
                                              module=name, subject="include", withholds=COMMANDS)
            elif id(statement) in top and _is(head, "project"):
                target = _project_directory(statement)
                if target is not None:
                    script.understood.add(statement[5].index)
                    moved[f":{target[0].removeprefix(':')}"] = (statement[5], target[1])
        for token in script.tokens:
            if token.index in script.understood or token.kind != "id":
                continue
            following = script.following(token)
            if token.value in {"include", "includeFlat"} and not _is(following, ":", "=", ",", ")", "."):
                script.note(token, "computed_include", FIELDS)
            elif token.value == "setProjectDir" or (token.value in {"projectDir", "buildFileName"} and _is(following, "=")):
                script.note(token, "project_dir", FIELDS)
            elif token.value == "name" and _is(following, "=") and token.index > 1 and _is(
                    script.tokens[token.index - 1], ".") and not _is(script.tokens[token.index - 2], "rootProject"):
                script.note(token, "project_dir", FIELDS)
        modules: dict[str, str | None] = {}
        # Gradle also runs the script of a parent that no include names.
        for name in (*names, *sorted(_parents(names) - set(names))):
            parents = _parents([name])
            token, target = moved.get(name, (None, name[1:].replace(":", "/")))
            directory = normpath(join(build, target))
            scope = {"line": token.line if token else None, "build": script.build, "module": name, "withholds": FIELDS}
            if any(parent in moved for parent in parents):
                self.review.add("project_dir", script.path, **scope)
                modules[name] = None
            elif target.startswith("/") or directory == ".." or directory.startswith("../"):
                self.review.add("outside_root", script.path, **scope)
                modules[name] = None
            else:
                modules[name] = "" if directory == "." else directory
        return modules

    def _read_module(self, script: _Script, module: str, local: bool) -> _Android | None:
        """Check one script. Return its android block when it builds an app."""
        if script.module is not None and _changes_other_projects(script):
            script.module = None
        android = _Android(script)
        plugins = _applied_plugins(script)
        applied = {plugin for _, plugin, _ in plugins}
        others = {kind for plugin, kind in _OTHER_PLUGINS.items() if plugin in applied}
        unknown = [plugin for _, plugin, _ in plugins if plugin is None or not _KNOWN_PLUGIN.fullmatch(plugin)]
        # An included script can apply the plugin. A script without a module scope already withholds every module.
        includes = script.module is not None and any(
            entry["reason"] == "included_script" and entry["file"] == script.path for entry in self.review)
        kind = "other"
        if others:
            kind = "unknown" if len(others) > 1 or _APP_PLUGIN in applied else others.pop()
        elif _APP_PLUGIN in applied or android.declares_id:
            kind = "app"
        elif android.blocks or includes or (
                unknown and (local or any("android" in (plugin or "").lower() for plugin in unknown)
                             or any(_ANDROID_WORD.fullmatch(str(token.value)) for token in script.tokens))):
            kind = "unknown"
        _check_plugins(script, plugins, local)
        if script.module is None or kind in {"app", "unknown"}:
            _check_leftovers(script)
        if kind == "unknown":
            self.review.add("application_plugin_unknown", script.path, build=script.build, module=module, withholds=FIELDS)
        if kind == "app":
            return android
        if module != ":" or kind != "other":
            self.other_modules.append({"build": script.build, "module": module, "kind": kind, "file": script.path})
        return None

    def _add_candidates(self, script: _Script, android: _Android, module: str, directory: str) -> None:
        label, review = script.build, self.review
        if android.test_build_type is not None and android.test_build_type not in android.build_types:
            review.add("unsupported_statement", script.path, build=label, module=module, subject="testBuildType",
                       withholds=("test_args",))
        namespace, main = android.namespace, None
        path = join(directory, "src/main", MANIFEST)
        scope = {"build": label, "module": module, "withholds": ("launch_component",)}
        found: list[dict[str, str | None]] = []
        hidden = self.unread(path)
        if hidden or path not in self.files:
            review.add("not_read" if hidden else "manifest_missing", hidden or path, **scope)
        else:
            try:
                main = _xml(self.files[path])
                declared = any(_is(token, "namespace") for token in script.tokens)
                package = main.get("package")
                if not declared and package and _PACKAGE.fullmatch(package):
                    namespace = package  # The older place for the namespace.
                found = _activities(main, namespace)
                if len(found) != 1:
                    review.add("several_launchers" if found else "no_launcher", path, **scope)
            except _Unclear as reason:
                review.add(str(reason), path, **scope)
        android.namespace = namespace
        variants = android.variants()
        if not variants:
            review.add("flavor_dimension", script.path, build=label, module=module, subject="flavorDimensions",
                       withholds=FIELDS)
        if any(android.application_id(*variant) is None for variant in variants):
            review.add("application_id_missing", script.path, build=label, module=module, withholds=IDENTITY)
        self.base_ids.setdefault(label, set()).add(
            android.default.application_id or (None if android.declares_id else namespace))
        launch = {name for item in found for name in item.values() if name}
        overlays = {name for flavors, build_type in variants
                    for name in (*flavors, _camel(flavors), build_type, _camel((*flavors, build_type))) if name}
        for name in sorted(overlays):
            path = join(directory, "src", name, MANIFEST)
            hidden = self.unread(path)
            if hidden:
                review.add("not_read", hidden, part=name, **scope)
            elif path in self.files:
                try:
                    changes = _overlay_can_change_launch(_xml(self.files[path]), launch, namespace)
                    if changes:
                        review.add("manifest_overlay", path, part=name, **scope)
                except _Unclear as reason:
                    review.add(str(reason), path, part=name, **scope)
        base = {"build": label, "module": module, "cwd": label}
        if any("variant" in entry["withholds"] for entry in review.applying(label, module)):
            # Without a certain list of variants there is nothing to name.
            self.candidates.append({**base, **_EMPTY})
            return
        for flavors, build_type in variants:
            variant = _camel((*flavors, build_type))
            entries = review.applying(label, module, (*flavors, _camel(flavors), build_type, variant))
            withheld = {field for entry in entries for field in entry["withholds"]}
            application_id = None if "application_id" in withheld else android.application_id(flavors, build_type)
            task = f"{module.removesuffix(':')}:" + "{}" + variant[:1].upper() + variant[1:]
            hide_launch = "launch_component" in withheld
            self.candidates.append({
                **base, **_EMPTY, "variant": variant, "flavors": list(flavors), "build_type": build_type,
                "application_id": application_id, "namespace": namespace,
                "activities": [] if hide_launch and len(found) < 2 else found,
                "launch_component": None if hide_launch or application_id is None else f"{application_id}/{found[0]['name']}",
                "build_args": None if "build_args" in withheld else ["./gradlew", task.format("assemble")],
                # Newer plugin versions create unit tests only for the tested build type.
                "test_args": None if "test_args" in withheld or build_type != android.test_build_type
                else ["./gradlew", task.format("test") + "UnitTest"]})

    # Package files -----------------------------------------------------------------

    def _json(self, path: str) -> dict[str, Any] | None:
        try:
            value = decode(self.files[path].encode())
            encode(value)  # JSON can escape half a character, which no report can hold.
        except (RecursionError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def read_packages(self) -> list[dict[str, Any]]:
        scripts: list[dict[str, Any]] = []
        for directory in sorted({dirname(path) for path in self.files if path.endswith(".json")}):
            path = join(directory, "package.json")
            package = self._json(path) if path in self.files else {}
            if package is None or not isinstance(package.get("scripts", {}), dict):
                self.review.add("invalid_json", path)
                package = {**(package or {}), "scripts": {}}
            scripts.extend(self._scripts(path, package))
            uses_expo = any(isinstance(package.get(key), dict) and "expo" in package[key]
                            for key in ("dependencies", "devDependencies"))
            self._expo(directory, uses_expo)
        return scripts

    def _scripts(self, path: str, package: dict[str, Any]) -> Iterator[dict[str, Any]]:
        directory = dirname(path)
        declared = package.get("packageManager")
        match = _PACKAGE_MANAGER.fullmatch(declared) if isinstance(declared, str) else None
        locks = {manager for name, manager in LOCKS.items() if join(directory, name) in self.present}
        manager = match[1] if match else (next(iter(locks)) if declared is None and len(locks) == 1 else None)
        if package.get("scripts") and manager is None:
            self.review.add("package_manager_unclear", path)
        for name, command in sorted(package.get("scripts", {}).items()):
            safe = _SCRIPT_NAME.fullmatch(name) is not None
            if not safe:
                self.review.add("script_name", path, subject=name[:128])
            if not isinstance(command, str):
                self.review.add("invalid_json", path, subject=name[:128])
                command = None
            elif shows_credential(command):
                self.review.add("credential_like_value", path, subject=name[:128])
                command = None
            yield {"file": path, "cwd": _label(directory), "name": name, "command": command,
                   "args": [manager, "run", name] if manager and safe else None}

    def _expo(self, directory: str, uses_expo: bool) -> None:
        path = join(directory, "app.json")
        config = self._json(path) if path in self.files else {}
        native, label = join(directory, "android"), _label(join(directory, "android"))
        withheld: tuple[str, ...] = () if native in self.builds else IDENTITY
        dynamic = sorted(name for name in APP_CONFIGS if join(directory, name) in self.present
                         or self.unread(join(directory, name)))
        hidden = self.unread(path)
        if not hidden and not dynamic and path not in self.files:
            return
        if hidden:
            if not uses_expo:
                return
            config = None
            self.review.add("not_read", hidden, build=label, withholds=withheld)
        elif config is None:
            self.review.add("invalid_json", path, build=label, withholds=withheld if uses_expo else ())
        elif not uses_expo and not isinstance(config.get("expo"), dict):
            return
        else:
            config = config.get("expo", config)
        android = config.get("android") if isinstance(config, dict) else None
        package = android.get("package") if isinstance(android, dict) else None
        if dynamic:
            self.review.add("dynamic_app_config", join(directory, dynamic[0]), build=label, withholds=withheld)
        elif config is not None and package is None:
            self.review.add("package_not_declared", path, build=label, withholds=withheld)
        elif config is not None and not (isinstance(package, str) and _PACKAGE.fullmatch(package)):
            self.review.add("invalid_application_id", path, build=label, withholds=withheld)
        elif config is not None and native in self.builds and self.base_ids.get(label, {package}) - {None, package}:
            self.review.add("expo_gradle_mismatch", path, build=label)
        if native in self.builds:
            return
        hidden = self.unread(native)
        self.review.add("not_read" if hidden else "native_project_not_generated", hidden or path, build=label,
                        withholds=("variant", "launch_component", *COMMANDS))
        known = not any("application_id" in entry["withholds"] for entry in self.review.applying(label, None))
        self.candidates.append({"build": label, "module": None, "cwd": _label(directory), **_EMPTY,
                                "application_id": package if known else None})


_EMPTY = {"variant": None, "flavors": [], "build_type": None, "application_id": None, "namespace": None,
          "activities": [], "launch_component": None, "build_args": None, "test_args": None}


def _label(directory: str) -> str:
    return directory or "."


def _parents(modules: Iterable[str]) -> set[str]:
    return {module[:at] for module in modules for at in range(1, len(module)) if module[at] == ":"}


_ROOT_DIRS = (["rootDir", ","], ["settingsDir", ","], ["rootProject", ".", "projectDir", ","])


def _project_directory(statement: list) -> tuple[str, str] | None:
    """Read ``project(":x").projectDir = file("path")`` or ``new File(rootDir, "path")``."""
    if len(statement) < 8 or not (_is(statement[4], ".") and _is(statement[5], "projectDir") and _is(statement[6], "=")):
        return None
    name, value = _value(statement[1:4]), statement[7:]
    if value and _is(value[0], "new"):
        value = value[1:]
    path = None
    if value and _is(value[0], "file"):
        path = _value(value[1:])
    elif len(value) > 4 and _is(value[0], "File") and [getattr(item, "value", None) for item in value[2:-2]] in _ROOT_DIRS:
        path = _value(value[-2:-1])
    return None if name is None or path is None or not _MODULE.fullmatch(name) or "\\" in path else (name, path)


# --- Public functions -------------------------------------------------------------------

def _check_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict) or set(request) != _KEYS:
        raise ValueError(f"request must contain exactly {', '.join(sorted(_KEYS))}")
    if type(request["schema"]) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")
    files, present, skipped = request["files"], request["present"], request["skipped"]
    if not isinstance(files, dict) or len(files) > MAX_FILES or any(
            not is_relative_path(path) or path.rsplit("/", 1)[-1] not in READ or not isinstance(text, str)
            or len(text) > MAX_FILE_BYTES for path, text in files.items()):
        raise ValueError("files must map bounded relative project paths to their text")
    if not isinstance(present, list) or len(present) > MAX_ENTRIES or any(
            not is_relative_path(path) or path.rsplit("/", 1)[-1] not in PRESENT for path in present):
        raise ValueError("present must list relative paths of known project files")
    if not isinstance(skipped, list) or len(skipped) > MAX_ENTRIES or any(
            not isinstance(item, dict) or set(item) != {"path", "reason"} or not is_relative_path(item["path"])
            or item["reason"] not in _SKIP_REASONS for item in skipped):
        raise ValueError("skipped must list relative paths with a known reason")
    variant, module = request["variant"], request["module"]
    if variant is not None and not (isinstance(variant, str) and _NAME.fullmatch(variant)):
        raise ValueError("variant must be a plain variant, flavor or build type name")
    if module is not None and not (isinstance(module, str) and (module == ":" or (
            module.startswith(":") and _MODULE.fullmatch(module)))):
        raise ValueError("module must be a Gradle path such as :app")
    return request


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Propose candidates and select one only when the caller's hint has a single, complete match."""
    request = _check_request(request)
    project = _Project(request)
    project.read_builds()
    scripts = project.read_packages()
    review, variant, module = project.review, request["variant"], request["module"]
    reported = {entry["file"] for entry in review if entry["reason"] == "not_read"}
    for path in sorted(project.skipped - reported):
        review.add("not_read", path)
    for item in project.candidates:
        parts = (*item["flavors"], _camel(tuple(item["flavors"])), item["build_type"], item["variant"])
        entries = review.applying(item["build"], item["module"], parts)
        item["status"] = "review" if any(entry["withholds"] for entry in entries) else "resolved"
        item["review"] = sorted({entry["reason"] for entry in entries})
    candidates = sorted(project.candidates, key=lambda item: (item["build"], item["module"] or "", item["variant"] or ""))

    matches = [] if variant is None else [
        item for item in candidates if module in (None, item["module"]) and variant in (
            item["variant"], item["build_type"], *item["flavors"])]
    # Another match can hide wherever the variants of a module in scope are unknown, unless it surely builds no app.
    gradle = {_label(build) for build in project.builds}
    no_app = {(item["build"], item["module"]) for item in project.other_modules if item["kind"] != "unknown"}
    incomplete = any("variant" in entry["withholds"] and (entry["build"], entry["module"]) not in no_app and (
        module is None or (entry["build"] in gradle and entry["module"] in (None, module))) for entry in review)
    if variant is None:
        status = "not_requested"
    elif len(matches) > 1:
        status = "ambiguous"
    elif incomplete:
        status = "incomplete"
    elif not matches:
        status = "not_found"
    else:
        status = "selected" if matches[0]["status"] == "resolved" else "unresolved"
    inputs = {path: sha(text.encode("utf-8", "surrogatepass")) for path, text in sorted(request["files"].items())}
    profile = None
    if status == "selected":
        profile = {"schema": SCHEMA_VERSION, **{key: value for key, value in matches[0].items() if key != "status"},
                   "inputs": inputs, "live_execution": "not_performed"}
    return {
        "schema": SCHEMA_VERSION,
        "outcome": "passed" if profile is not None else "inconclusive",
        "selection": {"variant": variant, "module": module, "status": status,
                      "matches": [{key: item[key] for key in ("build", "module", "variant")} for item in matches]},
        "profile": profile,
        "application_ids": sorted({item["application_id"] for item in candidates if item["application_id"]}),
        "candidates": candidates,
        "scripts": sorted(scripts, key=lambda item: (item["file"], item["name"])),
        "other_modules": sorted(project.other_modules, key=lambda item: (item["build"], item["module"])),
        "review": sorted(review, key=lambda item: (item["file"], item["line"] or 0, item["reason"], item["module"] or "",
                                                   item["part"] or "", item["subject"] or "")),
        "inputs": inputs,
        "not_searched": [".*", *NOT_SEARCHED],
        "live_execution": "not_performed",
    }


def load_request(root: str | Path, *, variant: str | None = None, module: str | None = None) -> dict[str, Any]:
    """Read the known project files below *root*. Links, dot folders and generated folders are not followed."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("the project root must be a directory and not a link")
    files: dict[str, str] = {}
    present: list[str] = []
    skipped: list[dict[str, str]] = []
    gradle: set[str] = set()
    entries = total = 0

    def skip(path: str, reason: str) -> None:
        if not is_relative_path(path):
            raise ValueError("the project contains a path name that cannot be reported")
        skipped.append({"path": path, "reason": reason})

    def unreadable(error: OSError) -> None:
        relative = Path(error.filename).relative_to(root).as_posix()
        if relative == ".":
            raise ValueError("the project root cannot be read") from error
        skip(relative, "unreadable")

    for current, directories, names in os.walk(root, onerror=unreadable):
        relative = Path(current).relative_to(root).as_posix()
        relative = "" if relative == "." else relative
        entries += len(directories) + len(names)
        if entries > MAX_ENTRIES:
            raise ValueError(f"the project has more than {MAX_ENTRIES} entries, select a smaller root")
        if {"build.gradle", "build.gradle.kts"} & set(names):
            gradle.add(relative)
        kept = []
        source_set = dirname(relative).rsplit("/", 1)[-1] == "src" and dirname(dirname(relative)) in gradle
        # Here a folder is named after a flavor or build type, and any of these names is allowed.
        source_sets = relative.rsplit("/", 1)[-1] == "src" and dirname(relative) in gradle
        for name in sorted(directories):
            path = join(relative, name)
            if name.startswith(".") or (name in NOT_SEARCHED and not source_sets) or (source_set and name in SOURCE_FOLDERS):
                continue
            if (root / path).is_symlink():
                skip(path, "symlink")
            elif name == "buildSrc":
                present.append(path)
            elif path.count("/") >= MAX_DEPTH:
                skip(path, "too_deep")
            else:
                kept.append(name)
        directories[:] = kept
        for name in sorted(names):
            path = join(relative, name)
            if name in PRESENT:
                if name == "gradlew" and (root / path).is_symlink():
                    skip(path, "symlink")
                else:
                    present.append(path)
            elif name in READ:
                if (root / path).is_symlink():
                    skip(path, "symlink")
                    continue
                try:
                    data = read(root / path, MAX_FILE_BYTES)
                    files[path] = data.decode("utf-8")
                except (OSError, ValueError):
                    skip(path, "unreadable")
                    continue
                total += len(data)
                if total > MAX_TOTAL_BYTES or len(files) > MAX_FILES:
                    raise ValueError("the project files exceed the size limit, select a smaller root")
    return {"schema": SCHEMA_VERSION, "files": files, "present": sorted(present),
            "skipped": sorted(skipped, key=lambda item: item["path"]), "variant": variant, "module": module}


def save_profile(path: str | Path, report: dict[str, Any]) -> None:
    """Write the selected profile to a new file."""
    if report["profile"] is None:
        raise ValueError("no profile was selected, so there is nothing to save")
    persist(path, encode(report["profile"]))
