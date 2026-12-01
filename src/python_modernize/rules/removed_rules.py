"""Removal rules: stdlib modules and APIs deleted in Python 3.12–3.15 (and typed aliases slated for removal).

Each rule carries the removal version as its ``since`` so it only fires for packages whose
floor already includes that release — code supporting Python 3.11 may still import ``imp``.
Findings are diagnostic-only: the replacement depends on what the project used the module
for, and the message names the documented successor.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING, ClassVar

from python_modernize.engine.context import Tri
from python_modernize.engine.rule import Edit, Rule, rule
from python_modernize.rules.stdlib_rules import _sub

if TYPE_CHECKING:
    from python_modernize.engine.context import FileContext

_REMOVED_312: dict[str, str] = {
    "distutils": "`setuptools` / `packaging` / `pip`/`build` front-end; `distutils.version.LooseVersion` -> `packaging.version.Version`",
    "imp": "`importlib` (`importlib.import_module`, `importlib.util.find_spec`, `importlib.reload`)",
    "asynchat": "`asyncio` protocols",
    "asyncore": "`asyncio` (`asyncio.create_server`, `start_server`)",
    "smtpd": "`aiosmtpd`",
}
_REMOVED_313: dict[str, str] = {
    "aifc": "`standard-aifc` (PyPI) or `wave`/`soundfile`",
    "audioop": "`audioop-lts` (PyPI)",
    "cgi": "`urllib.parse.parse_qsl` for query strings, `email.message.EmailMessage` / `multipart` for form bodies; `standard-cgi` (PyPI)",
    "cgitb": "`traceback`/`cProfile` or `standard-cgitb` (PyPI)",
    "chunk": "`standard-chunk` (PyPI)",
    "crypt": "`hashlib` for plain hashing; `bcrypt` / `argon2-cffi` for passwords; `crypt_r` (PyPI)",
    "imghdr": "`filetype`, `puremagic`, `python-magic`, or `standard-imghdr` (PyPI)",
    "lib2to3": "`ruff`, `pyupgrade`, or `libcst` for codemods (also `2to3` is gone)",
    "mailcap": "`mimetypes`",
    "msilib": "WiX Toolset / `msilib` alternatives; no stdlib replacement",
    "nis": "no replacement; use LDAP/SSSD clients",
    "nntplib": "`pynntp` (PyPI)",
    "ossaudiodev": "`pygame`/`sounddevice`/`pyaudio`",
    "pipes": "`subprocess`; `pipes.quote` -> `shlex.quote`",
    "sndhdr": "`filetype`, `puremagic`, `python-magic`",
    "spwd": "`python-pam` or `pwd`/`grp` plus NSS",
    "sunau": "`standard-sunau` (PyPI)",
    "telnetlib": "`telnetlib3` (asyncio) or `Exscript` (PyPI)",
    "uu": "`base64` (`b64encode`/`b64decode`)",
    "xdrlib": "`standard-xdrlib` (PyPI) or `struct`",
}


class _RemovedModules(Rule):
    _REMOVED: dict[str, str]

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in self._REMOVED:
                    ctx.emit(
                        self,
                        node,
                        message=f"`{alias.name}` was removed in Python {self.since_text}; use {self._REMOVED[root]}",
                    )
                    return
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            root = node.module.split(".", 1)[0]
            if root in self._REMOVED:
                ctx.emit(
                    self,
                    node,
                    message=f"`{node.module}` was removed in Python {self.since_text}; use {self._REMOVED[root]}",
                )


@rule
class Py312RemovedModules(_RemovedModules):
    id = "py312-removed-modules"
    roots = (ast.Import, ast.ImportFrom)
    needles = ()
    _REMOVED = _REMOVED_312
    since_text = "3.12"


@rule
class Py313RemovedModules(_RemovedModules):
    id = "py313-removed-modules"
    roots = (ast.Import, ast.ImportFrom)
    needles = ()
    _REMOVED = _REMOVED_313
    since_text = "3.13"


# Attributes / classes deleted in a specific release: dotted path -> replacement.
_API_312 = {
    "asyncio.coroutine": "remove `@asyncio.coroutine` and use `async def`",
    "asyncio.async": "`asyncio.ensure_future` (removed in 3.11)",
    "pkgutil.ImpImporter": "`importlib.abc.MetaPathFinder` / `importlib.util.find_spec`",
    "pkgutil.ImpLoader": "`importlib.abc.Loader`",
    "ssl.wrap_socket": "`ssl.SSLContext.wrap_socket()` (`context = ssl.create_default_context()`)",
    "unittest.TestCase.findTestCases": "`unittest.TestLoader().discover()` / `loadTestsFromModule()` (removed in 3.13)",
}
_API_313 = {
    "locale.resetlocale": '`locale.setlocale(locale.LC_ALL, "")`',
    "re.template": "inline flag `(?-template)`; removed in 3.13",
    "re.TEMPLATE": "removed in 3.13",
    "configparser.LegacyInterpolation": "`configparser.Interpolation()` (no interpolation) or `BasicInterpolation`",
    "urllib.request.URLopener": "`urllib.request.urlopen` (removed in 3.14)",
    "unittest.TestLoader.findTestCases": "`unittest.defaultTestLoader.discover()` (removed in 3.13)",
    "unittest.makeSuite": "`unittest.TestLoader().loadTestsFromTestCase()` (removed in 3.13)",
    "unittest.getTestCaseNames": "`unittest.TestLoader().getTestCaseNames()` (removed in 3.13)",
    "webbrowser.MacOSX": "`webbrowser.MacOSXOSAScript` (3.13; `webbrowser.MacOS` in 3.15)",
}
_API_314 = {
    "ast.Num": "`ast.Constant` (`ast.parse(...)` always produces `Constant`)",
    "ast.Str": "`ast.Constant`",
    "ast.Bytes": "`ast.Constant`",
    "ast.NameConstant": "`ast.Constant`",
    "ast.Ellipsis": "`ast.Constant` (`value=...`)",
    "pkgutil.get_loader": "`importlib.util.find_spec(name).loader`",
    "pkgutil.find_loader": "`importlib.util.find_spec`",
    "importlib.abc.ResourceReader": "`importlib.resources.abc.TraversableResources`",
    "importlib.abc.Traversable": "`importlib.resources.abc.Traversable`",
    "importlib.abc.TraversableResources": "`importlib.resources.abc.TraversableResources`",
    "pty.master_open": "`pty.openpty()`",
    "pty.slave_open": "`pty.openpty()`",
    "sqlite3.version": "`sqlite3.sqlite_version`",
    "sqlite3.version_info": "`sqlite3.sqlite_version_info`",
    "urllib.parse.Quoter": "use `urllib.parse.quote` (removed in 3.14)",
    "urllib.request.FancyURLopener": "`urllib.request.urlopen` / `build_opener` (removed in 3.14)",
    "asyncio.get_child_watcher": "`asyncio` child watchers were removed in 3.14; use `asyncio.run` on the main thread",
    "asyncio.set_child_watcher": "removed in 3.14",
}
_API_315 = {
    "ctypes.SetPointerType": "assign `pointer_type` on the type instead (removed in 3.15)",
    "glob.glob0": "`glob.glob(pattern, root_dir=...)`",
    "glob.glob1": "`glob.glob(pattern, root_dir=...)`",
    "http.server.CGIHTTPRequestHandler": "removed in 3.15; use a WSGI/ASGI server",
    "importlib.abc.Loader.load_module": "`importlib.abc.Loader.exec_module` (removed in 3.15)",
    "importlib.resources.files": "`importlib.resources.files(anchor)` with the package itself (`package=` keyword removed in 3.15)",
    "pathlib.PurePath.is_reserved": "`os.path.isreserved` (Windows; removed in 3.15)",
    "platform.java_ver": "removed in 3.15",
    "wave.Wave_read.getmark": "removed in 3.15",
    "wave.Wave_write.setmark": "removed in 3.15",
}


class _RemovedApi(Rule):
    _API: dict[str, str]
    since_text: str

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, (ast.Attribute, ast.Name)):
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            return
        targets = tuple(self._API)
        if ctx.resolves_to(node, *targets) is not Tri.YES:
            return
        resolution = ctx.resolve(node)
        if resolution is None:
            return
        replacement = self._API.get(resolution.path)
        if replacement is None:
            return
        ctx.emit(
            self,
            node,
            message=f"`{resolution.path}` was removed in Python {self.since_text}: use {replacement}",
        )


@rule
class Py312RemovedApi(_RemovedApi):
    id = "py312-removed-api"
    roots = (ast.Attribute, ast.Name)
    needles = ()
    any_needles = ("coroutine", "wrap_socket", "ImpImporter", "ImpLoader", "findTestCases")
    _API = _API_312
    since_text = "3.12"


@rule
class Py313RemovedApi(_RemovedApi):
    id = "py313-removed-api"
    roots = (ast.Attribute, ast.Name)
    needles = ()
    any_needles = (
        "resetlocale",
        "LegacyInterpolation",
        "makeSuite",
        "findTestCases",
        "getTestCaseNames",
        "MacOSX",
        "template",
    )
    _API = _API_313
    since_text = "3.13"


@rule
class Py314RemovedApi(_RemovedApi):
    id = "py314-removed-api"
    roots = (ast.Attribute, ast.Name)
    needles = ()
    any_needles = (
        "ast.Num",
        "ast.Str",
        "ast.Bytes",
        "ast.NameConstant",
        "ast.Ellipsis",
        "get_loader",
        "find_loader",
        "ResourceReader",
        "Traversable",
        "master_open",
        "slave_open",
        "sqlite3.version",
        "Quoter",
        "FancyURLopener",
        "get_child_watcher",
    )
    _API = _API_314
    since_text = "3.14"


@rule
class Py315RemovedApi(_RemovedApi):
    id = "py315-removed-api"
    roots = (ast.Attribute, ast.Name)
    needles = ()
    any_needles = (
        "SetPointerType",
        "glob0",
        "glob1",
        "CGIHTTPRequestHandler",
        "load_module",
        "is_reserved",
        "java_ver",
        "getmark",
        "setmark",
        "getmarkers",
    )
    _API = _API_315
    since_text = "3.15"


@rule
class TypingIoRe(Rule):
    """``typing.io`` / ``typing.re`` namespaces (removed in 3.13) -> plain ``typing`` / ``re`` names."""

    id = "typing-io-re"
    roots = (ast.ImportFrom, ast.Attribute)
    needles = ("typing",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module in ("typing.io", "typing.re")
        ):
            module = node.module
            names = {alias.name for alias in node.names}
            target = "typing" if module == "typing.io" else "re"
            if module == "typing.re" and not names <= {
                "Match",
                "Pattern",
                "escape",
                "fullmatch",
                "search",
                "sub",
                "subn",
                "split",
                "findall",
                "finditer",
                "compile",
                "purge",
                "Template",
            }:
                return
            if module == "typing.io" and not names <= {
                "IO",
                "TextIO",
                "BinaryIO",
                "BytesIO",
                "StringIO",
            }:
                return
            span = ctx.span(node)
            line_end = ctx.source.find("\n", span.start.offset)
            line = ctx.source[span.start.offset : line_end if line_end != -1 else len(ctx.source)]
            idx = line.find(module)
            if idx == -1:
                return
            if module == "typing.io" and not names <= {"IO", "TextIO", "BinaryIO"}:
                ctx.emit(
                    self,
                    node,
                    message="`typing.io.BytesIO`/`StringIO` are not in `typing`; import them from `io`",
                )
                return
            ctx.emit(
                self,
                node,
                suggestion=_sub(
                    ctx,
                    node,
                    (Edit(span.start.offset + idx, span.start.offset + idx + len(module), target),),
                    kind="module",
                ),
            )
        elif (
            isinstance(node, ast.Attribute)
            and ctx.resolves_to(
                node,
                "typing.io.IO",
                "typing.io.TextIO",
                "typing.io.BinaryIO",
                "typing.re.Match",
                "typing.re.Pattern",
            )
            is Tri.YES
        ):
            resolution = ctx.resolve(node)
            if resolution is None:
                return
            new = resolution.path.replace("typing.io.", "typing.").replace("typing.re.", "re.")
            span = ctx.span(node)
            ctx.emit(
                self,
                node,
                suggestion=_sub(ctx, node, (Edit(span.start.offset, span.end.offset, new),)),
            )


@rule
class TypingByteString(Rule):
    """``typing.ByteString`` / ``collections.abc.ByteString`` (deprecated 3.9, removed 3.17) -> ``bytes | bytearray | memoryview`` or ``collections.abc.Buffer``."""

    id = "typing-bytestring"
    roots = (ast.Name, ast.Attribute)
    needles = ("ByteString",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            return
        if ctx.resolves_to(node, "typing.ByteString", "collections.abc.ByteString") is not Tri.YES:
            return
        if not ctx.in_annotation(node):
            ctx.emit(
                self,
                node,
                message="`ByteString` is deprecated and removed in Python 3.17; use `collections.abc.Buffer` for readable buffers or `bytes | bytearray | memoryview`",
            )
            return
        parent = ctx.tree.parent(node)
        if isinstance(parent, (ast.Import, ast.ImportFrom)):
            return
        span = ctx.span(node)
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, "bytes | bytearray | memoryview"),),
            ),
        )
        builder.check(
            "`Buffer` (3.12) is the general replacement when only reading is needed; `bytes | bytearray | memoryview` keeps the exact `ByteString` members",
            verified_by="reading",
        )


@rule
class UnittestAssertAliases(Rule):
    """``self.assertEquals(...)`` and other removed 3.12 aliases -> modern ``unittest`` names."""

    id = "unittest-assert-aliases"
    roots = (ast.Call,)
    needles = ()
    any_needles = (
        "assertEquals",
        "assertNotEquals",
        "assertAlmostEquals",
        "assertNotAlmostEquals",
        "assertRegexpMatches",
        "assertRaisesRegexp",
        "failUnlessEqual",
        "failIfEqual",
        "failUnlessRaises",
        "failUnlessAlmostEqual",
        "failIfAlmostEqual",
    )

    _MAP: ClassVar[dict[str, str]] = {
        "assertEquals": "assertEqual",
        "assertNotEquals": "assertNotEqual",
        "assertAlmostEquals": "assertAlmostEqual",
        "assertNotAlmostEquals": "assertNotAlmostEqual",
        "assertRegexpMatches": "assertRegex",
        "assertNotRegexpMatches": "assertNotRegex",
        "assertRaisesRegexp": "assertRaisesRegex",
        "failUnlessEqual": "assertEqual",
        "failIfEqual": "assertNotEqual",
        "failUnless": "assertTrue",
        "failIf": "assertFalse",
        "failUnlessRaises": "assertRaises",
        "failUnlessAlmostEqual": "assertAlmostEqual",
        "failIfAlmostEqual": "assertNotAlmostEqual",
    }

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr not in self._MAP
        ):
            return
        if not (ctx.in_test_file() or ctx.in_testcase_class(node)):
            return
        new_name = self._MAP[node.func.attr]
        span = ctx.span(node.func)
        text = ctx.segment(node.func)
        new = text[: -len(node.func.attr)] + new_name
        ctx.emit(
            self, node, suggestion=_sub(ctx, node, (Edit(span.start.offset, span.end.offset, new),))
        )
